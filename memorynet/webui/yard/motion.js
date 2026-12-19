// Leswi motion system, step 2 (2026-11-05): the base the members' motions play on.
//  - Motions are DATA, not code: a member writes a few key moments in plain joint words (the v2.7 format they already have:
//    { len, keys: [{ t, 右肩外: 80, 头歪: 7 }, ...] }); the software eases between them.
//  - Clips from the motion library (Quaternius UAL, CC0) are moved onto each body: arms and legs point the way the library's
//    bones point, the body and head turn the way the library's turn, the hips sink and rise by the same share of her height.
//  - Layers: a base (standing, walking, running...) and one action on top. An action only takes the joints it writes (a wave
//    takes the right arm; the legs keep walking), or the upper body, or all of her; it fades in and out. Changing the base
//    cross-fades. Nothing is written for one body: bones are found by name (the shared skeleton), sizes from her own blocks.
import * as THREE from './three/three.module.js';
import { seizaPose } from './cushion_motion.js';
import { visibleMotionParts, isSoftPart } from './motion_check_body.js';
const D = Math.PI / 180, V3 = THREE.Vector3, Q = THREE.Quaternion;
const smooth = (x) => { x = Math.min(1, Math.max(0, x)); return x * x * (3 - 2 * x); };

export function bodyBox(p) {
  const q = p._box ||= { ...p, source: p, matrix: new THREE.Matrix4(), c: new V3(), axes: [new V3(), new V3(), new V3()], half: [], min: new V3(), max: new V3() };
  const e = q.matrix.multiplyMatrices(p.bone.matrixWorld, p.matrix).elements, { axes, half } = q;
  axes[0].set(e[0], e[1], e[2]); axes[1].set(e[4], e[5], e[6]); axes[2].set(e[8], e[9], e[10]);
  for (let i = 0; i < 3; i++) half[i] = p.size.getComponent(i) * axes[i].length() / 2;
  axes.forEach(a => a.normalize());
  const shear = axes.some((a, i) => axes.some((b, j) => i !== j && Math.abs(a.dot(b)) > 1e-5));
  if (shear && !p.conservativeShearBounds)
    throw Error('碰撞体变换含剪切，不能按长方体核验');
  q.c.set(e[12], e[13], e[14]);
  for (const k of ['x', 'y', 'z']) {
    const extent = axes.reduce((s, a, i) => s + Math.abs(a[k]) * half[i], 0);
    q.min[k] = q.c[k] - extent; q.max[k] = q.c[k] + extent;
  }
  if (shear) {
    half[0] = (q.max.x - q.min.x) / 2; half[1] = (q.max.y - q.min.y) / 2; half[2] = (q.max.z - q.min.z) / 2;
    axes[0].set(1, 0, 0); axes[1].set(0, 1, 0); axes[2].set(0, 0, 1);
  }
  return q;
}
// SAT includes edge cross products; penetration is the minimum translation to separate,
// including containment (the thin skirt's thickness alone must never hide a buried leg).
export function penetration(a, b) {
  if (!overlap(a, b)) return 0;
  let depth = Infinity;
  const onAxis = n => {
    let d = -Math.abs((b.c.x - a.c.x) * n.x + (b.c.y - a.c.y) * n.y + (b.c.z - a.c.z) * n.z);
    for (let i = 0; i < 3; i++) d += a.half[i] * Math.abs(a.axes[i].dot(n)) + b.half[i] * Math.abs(b.axes[i].dot(n));
    if (d <= 0) return 0;
    depth = Math.min(depth, d); return d;
  };
  for (const n of a.axes) if (!onAxis(n)) return 0;
  for (const n of b.axes) if (!onAxis(n)) return 0;
  const n = new V3();
  for (const x of a.axes) for (const y of b.axes) { n.crossVectors(x, y); if (n.lengthSq() > 1e-12 && !onAxis(n.normalize())) return 0; }
  return depth;
}
export const overlap = (a, b) => a.max.x > b.min.x && b.max.x > a.min.x && a.max.y > b.min.y &&
  b.max.y > a.min.y && a.max.z > b.min.z && b.max.z > a.min.z;

// ---------------------------------------------------------------- the skeleton, as the motions see it
const ORDER = ['AllBody', 'UpBody', 'UpperBody', 'AllHead', 'Head', 'LeftArm', 'LeftForeArm', 'LeftHand', 'RightArm', 'RightForeArm', 'RightHand',
               'DownBody', 'LeftLeg', 'LeftLowerLeg', 'LeftFoot', 'RightLeg', 'RightLowerLeg', 'RightFoot'];
const UPPER = new Set(['UpBody', 'UpperBody', 'AllHead', 'Head', 'LeftArm', 'LeftForeArm', 'LeftHand', 'RightArm', 'RightForeArm', 'RightHand']);
const CHILD = { LeftArm: 'LeftForeArm', LeftForeArm: 'LeftHand', RightArm: 'RightForeArm', RightForeArm: 'RightHand',
                LeftLeg: 'LeftLowerLeg', LeftLowerLeg: 'LeftFoot', RightLeg: 'RightLowerLeg', RightLowerLeg: 'RightFoot' };
export function makeRig(person) {
  const by = person.byName, b = {}, rest = {};
  for (const n of ORDER) if (by[n]) b[n] = by[n];
  person.wrap.updateMatrixWorld(true);                // (once, when she is set up)
  const wq = person.wrap.getWorldQuaternion(new Q()).invert();
  for (const n in b) rest[n] = { q: b[n].quaternion.clone(), p: b[n].position.clone(), mq: wq.clone().multiply(b[n].getWorldQuaternion(new Q())),
                                 mp: b[n].getWorldPosition(new V3()).applyQuaternion(wq) };
  // which side is her left (the shared skeleton: Left* at -x, she faces -z); kept as numbers so another body may differ
  const sideX = { 左: Math.sign(rest.LeftLeg.mp.x - rest.RightLeg.mp.x) || -1 };
  sideX.右 = -sideX.左;
  const facing = new V3(0, 0, sideX.左 < 0 ? -1 : 1);            // (left at -x -> facing -z)
  // her sizes, from her own blocks
  const box = (bone) => { const own = bone.userData.own || []; if (!own.length) return null;
    const bb = new THREE.Box3(); for (const e of own) { bb.expandByPoint(new V3(...e.from)); bb.expandByPoint(new V3(...e.to)); } return bb; };
  // (a body that isn't made of blocks -- an imported VRM: her head and chest sized from where her joints are)
  const span = (a, c) => rest[a] && rest[c] ? rest[a].mp.distanceTo(rest[c].mp) : 0;
  const headGuess = (() => { const h = rest.Head.mp, s = Math.max(span('AllHead', 'Head') * 2.4, span('LeftArm', 'RightArm') * 0.55);
    return new THREE.Box3().setFromCenterAndSize(h.clone().add(new V3(0, s * 0.42, 0)), new V3(s * 0.85, s, s * 0.9)); })();
  // (11-05: DeepSeek's head bone carries her ear fins, not her head -- their span (16.8 wide, 2.2 tall) was taken for her
  //  head, and every "hand to her chin / cheek" went wrong. The blocks on the head bone are used only if they look like a
  //  head: each side between half and twice the size her joints suggest. Otherwise the size from her joints, as for the rest.)
  const headOwn = b.Head && box(b.Head), gs = headGuess.getSize(new V3());
  const headOk = headOwn && (() => { const s = headOwn.getSize(new V3()); return ['x', 'y', 'z'].every(k => s[k] > gs[k] * 0.5 && s[k] < gs[k] * 2); })();
  const headBox = headOk ? headOwn : headGuess;
  const chestBox = (b.UpperBody && box(b.UpperBody)) || (() => { const w = span('LeftArm', 'RightArm');
    return new THREE.Box3().setFromCenterAndSize(rest.UpperBody.mp.clone().add(new V3(0, w * 0.15, 0)), new V3(w * 0.8, w * 0.7, w * 0.5)); })();
  const hipY = rest.LeftLeg.mp.y, footY = rest.LeftFoot ? rest.LeftFoot.mp.y : 4;
  const arm = { a: rest.LeftArm.mp.distanceTo(rest.LeftForeArm.mp), b: rest.LeftForeArm.mp.distanceTo(rest.LeftHand.mp) * 1.18 };
  // how far her arms already hang out from her sides at rest (v2.7 gave the walk's arm angles from straight down)
  const ad = rest.LeftForeArm.mp.clone().sub(rest.LeftArm.mp);
  let armOut = Math.atan2(Math.abs(ad.x), -ad.y);
  // her own frame: joint words turn each joint about her front/side/up axes as they sit on that joint; a body whose joints
  // are set the other way round (an imported one, turned to face like ours) has that turn taken out
  const F = rest.AllBody.mq.clone(), Fi = F.clone().invert();
  // moving her hips: from her model space into the space the hips joint is given in (an imported body may be scaled)
  const pq = wq.clone().multiply(b.AllBody.parent.getWorldQuaternion(new Q())), ps = b.AllBody.parent.getWorldScale(new V3()).x / person.wrap.getWorldScale(new V3()).x;
  const pqi = pq.clone().invert();
  const toParent = (v) => v.clone().applyQuaternion(pqi).divideScalar(ps);
  // every joint between the ones motions move (an imported body has shoulders, upper chest...), top down, to keep up to date
  const order = []; const seen = new Set();
  for (const n of ORDER) { const bone = b[n]; if (!bone) continue; const chain = [];
    for (let o = bone; o && o !== b.AllBody.parent; o = o.parent) chain.unshift(o);
    for (const o of chain) if (!seen.has(o)) { seen.add(o); order.push(o); } }
  const rig = { person, b, rest, sideX, facing, headBox, chestBox, hipY, footY, arm, armOut, F, Fi, toParent, order,
                restMat: {}, layers: { base: null, prev: null, act: null } };
  // (an imported body stands with its arms straight out, a T: let them down to hang as ours do, 20° from her sides)
  if (armOut > 50 * D) {
    rig._wq = wq;
    for (const n of ['左', '右']) { const L = n === '左' ? 'Left' : 'Right';
      aimBone(rig, L + 'Arm', new V3(sideX[n] * Math.sin(20 * D), -Math.cos(20 * D), 0));
      rest[L + 'Arm'].q.copy(b[L + 'Arm'].quaternion); }
    person.wrap.updateMatrixWorld(true);
    for (const n in b) { rest[n].mq = wq.clone().multiply(b[n].getWorldQuaternion(new Q())); rest[n].mp = b[n].getWorldPosition(new V3()).applyQuaternion(wq); }
    rig.armOut = 20 * D;
  }
  for (const n in b) rig.restMat[n] = b[n].matrixWorld.clone();
  rig.restInv = {}; for (const n in b) rig.restInv[n] = rig.restMat[n].clone().invert();
  rig.restWorld = new Map(); rig.extraRest = [];
  person.wrap.traverse(bone => {
    rig.restWorld.set(bone, bone.matrixWorld.clone());
    if (bone.isBone && !Object.values(b).includes(bone)) rig.extraRest.push({ bone, q: bone.quaternion.clone() });
  });
  // blocks hung from her waist in front of her thighs, reaching below her hips (see lapDrape)
  rig.hangers = [];
  const joints = new Set(Object.values(b));
  person.wrap.traverse(bone => {
    if (!bone.isBone || joints.has(bone) || !(bone.userData.own || []).length) return;
    let j = bone.parent; while (j && !joints.has(j)) j = j.parent;
    if (!j || ![b.AllBody, b.UpBody, b.UpperBody, b.DownBody].includes(j)) return;
    const pivot = bone.getWorldPosition(new V3()).applyQuaternion(wq);
    let low = null;
    for (const e of bone.userData.own) for (const p of blockCorners(bone, e)) { p.applyQuaternion(wq); if (!low || p.y < low.y) low = p; }
    const side = Math.abs(pivot.x - rest.LeftLeg.mp.x) < Math.abs(pivot.x - rest.RightLeg.mp.x) ? 'Left' : 'Right';
    if (low.y >= rest[side + 'Leg'].mp.y || (pivot.z - rest[side + 'Leg'].mp.z) * facing.z <= 0) return;
    rig.hangers.push({ bone, side, q: bone.quaternion.clone(), mq: wq.clone().multiply(bone.getWorldQuaternion(new Q())), down: low.sub(pivot).normalize() });
  });
  // her feet: the tip of the toe and the back of the heel, where they touch the floor at rest (from her own boots, or, for
  // a body without blocks, from her ankle height); the floor check uses these, so a foot on its toes stands on its toes
  const fz = facing.z || -1;
  rig.sole = {};
  for (const L of ['Left', 'Right']) {
    // (the boots hang in groups under the foot: all of them are counted)
    const fb = b[L + 'Foot'] && (() => { const bb = new THREE.Box3(); let any = false;
      b[L + 'Foot'].traverse(o => { for (const e of (o.userData && o.userData.own) || []) { bb.expandByPoint(new V3(...e.from)); bb.expandByPoint(new V3(...e.to)); any = true; } });
      return any ? bb : null; })();
    const an = rest[L + 'Foot'] && rest[L + 'Foot'].mp; if (!an) continue;
    if (fb) { const c = fb.getCenter(new V3());
      rig.sole[L] = [new V3(c.x, fb.min.y, fz < 0 ? fb.min.z : fb.max.z), new V3(c.x, fb.min.y, fz < 0 ? fb.max.z : fb.min.z)];
      rig.footLen = Math.max(rig.footLen || 0, fb.max.z - fb.min.z); }
    else { const fl = footY * 1.6; rig.footLen = fl;
      rig.sole[L] = [new V3(an.x, 0, an.z + fz * fl * 0.75), new V3(an.x, 0, an.z - fz * fl * 0.25)]; }
  }
  rig.footLen = rig.footLen || footY * 1.6;
  // Measure the underside with both thighs horizontal, including their visible hip/cloth blocks.
  // Corners include element rotations and all transforms between the thigh and its children.
  rig.seatOffset = null;
  let underside = Infinity;
  for (const L of ['Left', 'Right']) {
    const leg = b[L + 'Leg'], lower = b[L + 'LowerLeg'];
    if (!leg || !lower) continue;
    const hip = leg.getWorldPosition(new V3()), knee = lower.getWorldPosition(new V3());
    const turn = new Q().setFromUnitVectors(knee.sub(hip).normalize(), facing);
    const visit = bone => {
      if (bone === lower) return;
      for (const e of bone.userData.own || []) {
        if (e.visibility === false || (e.faces && !Object.values(e.faces).some(f => f.texture != null))) continue;
        for (const p of blockCorners(bone, e)) underside = Math.min(underside, p.sub(hip).applyQuaternion(turn).y);
      }
      for (const child of bone.children) if (child.isBone) visit(child);
    };
    visit(leg);
  }
  if (Number.isFinite(underside)) rig.seatOffset = -underside;
  rig.seatCloth = [];
  person.wrap.traverse(bone => {
    if (!/_(?:Skirt|Robe|Train)_P\d+_\d+$|_Tab_\d+$/i.test(bone.name)) return;
    rig.seatCloth.push({ bone, q: bone.quaternion.clone() });
  });
  person.rig = rig;
  return rig;
}
// Actual visible cuboid corners in world space; a panel remains a panel, never a guessed capsule.
export function blockCorners(bone, e) {
  const o = new V3(...(e.origin || bone.userData.origin)), local = new V3(...bone.userData.origin);
  const q = new Q().setFromEuler(new THREE.Euler(...(e.rotation || [0, 0, 0]).map(v => v * D), 'ZYX'));
  const points = [];
  for (const x of [e.from[0], e.to[0]]) for (const y of [e.from[1], e.to[1]]) for (const z of [e.from[2], e.to[2]])
    points.push(new V3(x, y, z).sub(o).applyQuaternion(q).add(o).sub(local).applyMatrix4(bone.matrixWorld));
  return points;
}
// A desk is approached from the side of the actual chair, before lowering or moving inward.
// The provider supplies its measured bounds in the person's frame, never style-specific leg offsets.
function deskSeatPose(rig, progress) {
  const W = rig.person.wrap, seat = rig.person.chair, bounds = seat?.userData.motionBounds;
  if (!bounds || rig.seatOffset === null) return;
  const b = rig.b, R = rig.rest, t = Math.max(0, Math.min(1, progress));
  const ramp = (a, c) => smooth((t - a) / (c - a));
  seat.updateMatrixWorld(true);
  const s = W.worldToLocal(seat.localToWorld(seat.userData.sit.clone()));
  const hip0 = R.LeftLeg.mp.clone().add(R.RightLeg.mp).multiplyScalar(0.5);
  const edge = bounds.sideSign === 1 ? bounds.max.x + bounds.bodyHalfWidth : bounds.min.x - bounds.bodyHalfWidth;
  const side = (edge - hip0.x) * ramp(0, 0.2) * (1 - ramp(0.65, 0.9));
  const hip = hip0.clone(); hip.x = hip0.x + side;
  hip.z += ((bounds.fit?.z ?? s.z) - hip0.z) * ramp(0.2, 0.4);
  hip.y += ((bounds.fit?.y ?? s.y + rig.seatOffset) - hip0.y) * ramp(0.4, 0.65);
  b.AllBody.position.copy(R.AllBody.p).add(rig.toParent(hip.clone().sub(hip0)));
  refresh(rig);
  for (const L of ['Left', 'Right']) {
    const f = R[L + 'Foot'].mp.clone();
    f.x += side;
    // Feet clear the chair's front edge before entering sideways; knees bend toward them.
    const front = bounds.fit?.footZ ?? bounds.min.z - rig.footLen * 0.5;
    f.z += (front - f.z) * ramp(0.2, 0.4);
    groundedDeskLeg(rig, L, f); refresh(rig);
  }

}
function groundedDeskLeg(rig, side, target) {
  const bounds = rig.person.chair.userData.motionBounds, parts = bounds.legParts?.[side];
  const put = point => { legIK(rig, side, point, 0); rig.b[side + 'Leg'].updateWorldMatrix(false, true); };
  put(target);
  if (!parts) return;
  const score = () => {
    let sum = 0, ground = Infinity;
    for (const part of parts) {
      const box = bodyBox(part);
      if (part.role === 'foot') ground = Math.min(ground, box.min.y);
      for (const obstacle of bounds.obstacles) {
        const d = Math.max(0, penetration(box, obstacle) - bounds.tolerance);
        sum += d * d;
      }
    }
    // A reachable ankle is insufficient: the actual boot sole must remain on the floor.
    const gap = Math.max(0, Math.abs(ground) - bounds.tolerance);
    return sum + gap * gap;
  };
  let least = score(), chosen = target;
  if (least < 1e-10) return;
  for (const dx of [0, -0.5, 0.5, -1, 1]) for (const dz of [0, -0.5, 0.5, -1, 1]) {
    const point = target.clone().add(new V3(dx * rig.footLen, 0, dz * rig.footLen));
    put(point);
    const value = score();
    if (value < least) { least = value; chosen = point; }
  }
  for (const step of [0.25, 0.0625]) {
    const center = chosen;
    for (const dx of [-step, 0, step]) for (const dz of [-step, 0, step]) {
      const point = center.clone().add(new V3(dx * rig.footLen, 0, dz * rig.footLen));
      put(point); const value = score();
      if (value < least) { least = value; chosen = point; }
    }
  }
  put(chosen);
}
// Fit grounded legs to the actual seat. Height is determined ONLY by underside contact;
// the search changes fore/aft position and knee bend, never scale, seat height or tolerance.
export function fitDeskSeat(rig, obstacles, tolerance) {
  const W = rig.person.wrap, b = rig.b, R = rig.rest, bounds = rig.person.chair.userData.motionBounds;
  rig._wq = W.getWorldQuaternion(new Q()).invert();
  const s = W.worldToLocal(rig.person.chair.localToWorld(rig.person.chair.userData.sit.clone()));
  const hip0 = R.LeftLeg.mp.clone().add(R.RightLeg.mp).multiplyScalar(0.5);
  const parts = rig.person.motionParts.filter(p => ['body', 'leg', 'foot'].includes(p.role));
  const supports = parts.filter(p => {
    for (let bone = p.bone; bone; bone = bone.parent) {
      if (bone === b.LeftLowerLeg || bone === b.RightLowerLeg) return false;
      if (bone === b.LeftLeg || bone === b.RightLeg) return true;
    }
    return false;
  });
  const seatTop = bounds.seatTop;
  let best;
  for (const dz of [0, -0.5, -1, -1.5, 0.5]) for (const forward of [0, 0.5, 1, 1.5, 2]) {
    const z = s.z + dz * rig.footLen / 4, footZ = bounds.min.z - forward * rig.footLen / 4;
    let y = seatTop + rig.seatOffset;
    const pose = () => {
      b.AllBody.position.copy(R.AllBody.p).add(rig.toParent(new V3(0, y - hip0.y, z - hip0.z)));
      refresh(rig);
      for (const L of ['Left', 'Right']) {
        const foot = R[L + 'Foot'].mp.clone(); foot.z = footZ;
        legIK(rig, L, foot, 0); refresh(rig);
      }
      W.updateMatrixWorld(true);
    };
    for (let step = 0; step < 8; step++) {
      pose();
      const low = Math.min(...supports.map(p => bodyBox(p).min.y));
      const gap = seatTop - W.worldToLocal(new V3(0, low, 0)).y;
      if (Math.abs(gap) < 1e-5) break;
      y += gap;
    }
    pose();
    let score = 0, worst = 0;
    for (const part of parts) {
      const box = bodyBox(part);
      if (part.role === 'foot' && box.min.y < -tolerance) score += box.min.y ** 2;
      for (const obstacle of obstacles) {
        const depth = Math.max(0, penetration(box, obstacle) - tolerance);
        score += depth * depth; worst = Math.max(worst, depth);
      }
    }
    const gap = Math.min(...supports.map(p => bodyBox(p).min.y)) - seatTop;
    const supported = supports.some(part => {
      const box = bodyBox(part), point = box.c.clone();
      box.axes.forEach((axis, i) => point.addScaledVector(axis, -Math.sign(axis.y) * box.half[i]));
      return Math.abs(point.y - seatTop) <= tolerance && bounds.seatBoxes.some(seat => {
        const delta = point.clone().sub(seat.c);
        return [0, 2].every(i => Math.abs(delta.dot(seat.axes[i])) <= seat.half[i]);
      });
    });
    if (!supported) score += rig.hipY ** 2;
    const result = { z, y, footZ, score, worst, supportGap: gap, supported };
    if (!best || score < best.score) best = result;
  }
  bounds.fit = best;
  bounds.obstacles = obstacles;
  bounds.tolerance = tolerance;
  bounds.legParts = Object.fromEntries(['Left', 'Right'].map(side => [side, parts.filter(p => {
    for (let n = p.bone; n; n = n.parent) if (n === b[side + 'Leg']) return true;
    return false;
  })]));
  // Pick an approach side using rigid geometry, including nearby beds/shelves.
  // The independent full-motion rehearsal still checks every frame at 60/120 fps.
  const rigid = rig.person.motionParts.filter(p => p.role !== 'skirt' && p.role !== 'accessory');
  let pathScore = Infinity, sideSign = -1;
  for (const sign of [-1, 1]) {
    bounds.sideSign = sign;
    let score = 0;
    for (let frame = 0; frame <= 20; frame++) {
      for (const name in b) { b[name].quaternion.copy(R[name].q); b[name].position.copy(R[name].p); }
      deskSeatPose(rig, frame / 20);
      if (rig.person.deskHands) keyboardHands(rig, 0, frame / 20);
      W.updateMatrixWorld(true);
      for (const p of rigid) for (const obstacle of obstacles) {
        const d = Math.max(0, penetration(bodyBox(p), obstacle) - tolerance); score += d * d;
      }
    }
    if (score < pathScore) { pathScore = score; sideSign = sign; }
  }
  bounds.sideSign = sideSign;
  for (const name in b) { b[name].quaternion.copy(R[name].q); b[name].position.copy(R[name].p); }
  W.updateMatrixWorld(true);
  return best;
}
// (only the joints motions move are brought up to date while working -- not every hair and cloth bone under them)
function refresh(rig) {
  rig.b.AllBody.parent.updateWorldMatrix(true, false);
  for (const o of rig.order) o.updateWorldMatrix(false, false);
}
const STANCE = 0.8;                                 // (how far apart her feet stand, against how she was built)
const inFrame = (rig, q) => q.premultiply(rig.Fi).multiply(rig.F);   // (a turn about her own axes, as that joint carries them)
// model space (her own, as she stands at the origin) <-> world
const tmpQ = new Q(), tmpQ2 = new Q(), tv = new V3(), tv2 = new V3();
function modelQ(rig, bone, out) { return out.copy(rig._wq).multiply(bone.getWorldQuaternion(tmpQ2)); }
function setModelQ(rig, bone, qModel) {            // give a bone the turn qModel (in her model space), through its parent
  modelQ(rig, bone.parent, tmpQ); bone.quaternion.copy(tmpQ.invert().multiply(qModel)); bone.updateWorldMatrix(false, false);
}
function aimBone(rig, name, dirModel) {           // turn a limb so that it points along dirModel; its twist follows its parent
  const bone = rig.b[name], child = CHILD[name] && rig.b[CHILD[name]]; if (!bone || !child) return;
  const pq = modelQ(rig, bone.parent, new Q()), q0 = pq.clone().multiply(rig.rest[name].q);
  const now = child.position.clone().normalize().applyQuaternion(q0);
  const target = new Q().setFromUnitVectors(now, dirModel.clone().normalize()).multiply(q0);
  bone.quaternion.copy(pq.invert().multiply(target)); bone.updateWorldMatrix(false, false);
}

// ---------------------------------------------------------------- 1) motions written in joint words
// whole body (turns round her hips): 全身转 全身前后 全身侧翻   upper body only: 弯腰   head: 头点 头转 头歪
// arms: 左肩前 左肩外 左肩扭 左肘弯 左肘侧   legs: 左腿前 左腿外 左腿扭 左膝弯 (and 右...)   hands: 左手到 + 左手到程度
// wings: 翅膀后收   tail: 尾巴翘   liveliness: 活跃   (表情 is kept for when the faces can change)
// (2026-11-05, from the YSM study: poses need the waist and the chest to turn and tilt apart -- the S line -- the wrists,
//  and her weight on one foot)
//   waist: 弯腰 (forward +) 腰转 (to her left +) 腰歪 (to her left +)   chest: 挺胸 (chest out, back +) 胸转 胸歪
//   wrists: 左手腕弯 (palm forward/up +) 左手腕转   weight: 重心 (-1..1, + = onto her left foot; the other leg eases)
//   (11-05) 下沉: her whole body lowered, in parts of her hip height (0.35 = sitting on a chair, ~1 = lying on the floor) --
//   lying or sitting, her body has to come down; turning round her hips alone left her floating at hip height
//   (11-05) 坐到 + 坐到程度 (0..1): her hips come down onto the seat of the thing named (a chair: 坐到: '椅子') -- its height
//   and where it is come from the chair itself, so one motion fits any chair. With no such thing there, it does nothing
//   (11-05) 脚着地 (0..1): sitting on something (坐到), her feet go flat onto the floor a thigh's length in front of her hips,
//   knees together, the legs bent to fit -- for a seat lower than her knees (a sofa), where set leg angles put her feet
//   through the floor and the floor check lifted her off the seat
export const WORDS = ['全身转', '全身前后', '全身侧翻', '下沉', '坐到', '坐到程度', '脚着地', '弯腰', '腰转', '腰歪', '挺胸', '胸转', '胸歪', '头点', '头转', '头歪', '重心',
  '翅膀后收', '尾巴翘', '尾巴侧', '尾巴绕', '活跃', '表情',
  ...['左', '右'].flatMap(n => ['肩前', '肩外', '肩扭', '肘弯', '肘侧', '手腕弯', '手腕转', '腿前', '腿外', '腿扭', '膝弯', '脚跟抬', '手到', '手到程度'].map(w => n + w))];
//   (MMD study) feet: 左脚跟抬 -- the heel lifted, standing on the toes, degrees
function sample(k, ch, t) {
  if (typeof k[0][ch] === 'string') { let v = k[0][ch]; for (const x of k) if (x.t <= t) v = x[ch]; return v; }
  if (t <= k[0].t) return k[0][ch];
  for (let i = 0; i < k.length - 1; i++) if (t <= k[i + 1].t) { const a = k[i], b = k[i + 1], u = smooth((t - a.t) / (b.t - a.t || 1)); return a[ch] + (b[ch] - a[ch]) * u; }
  return k[k.length - 1][ch];
}
// Index sparse keyframes once. Rehearsals copy the motion data, so keep this index out of it.
const channels = new WeakMap();
function tracksOf(keys) {
  if (channels.has(keys)) return channels.get(keys);
  const tracks = new Map();
  for (const key of keys) for (const channel of Object.keys(key)) {
    if (channel === 't' || key[channel] === undefined) continue;
    if (!tracks.has(channel)) tracks.set(channel, []);
    tracks.get(channel).push(key);
  }
  channels.set(keys, tracks);
  return tracks;
}
export function wordsAt(m, t) {
  const p = {};
  for (const [c, track] of tracksOf(m.keys)) p[c] = sample(track, c, t);
  // Sitting inherits the accepted sofa tail; authored tails and reclining stay untouched.
  if (m.chair && !m.lie && p.尾巴侧 === undefined && p.尾巴绕 === undefined) {
    const weight = p.坐到程度 ?? 1;
    p.尾巴侧 = 85 * weight; p.尾巴绕 = 165 * weight;
  }
  return p;
}
// which joints a words-motion takes (its mask)
function wordsMask(m) {
  if (m._mask) return m._mask;
  const mk = new Set();
  for (const c of tracksOf(m.keys).keys()) {
    if (/^全身/.test(c)) mk.add('AllBody');
    if (c === '弯腰' || /^腰/.test(c)) mk.add('UpBody');
    if (c === '挺胸' || /^胸/.test(c)) mk.add('UpperBody');
    if (/^头/.test(c)) mk.add('Head');
    if (c === '下沉' || c === '坐到程度') mk.add('AllBody');
    if (c === '重心') for (const n of ['AllBody', 'UpBody', 'LeftLeg', 'RightLeg', 'LeftLowerLeg', 'RightLowerLeg', 'LeftFoot', 'RightFoot']) mk.add(n);
    for (const n of ['左', '右']) {
      const L = n === '左' ? 'Left' : 'Right';
      if (c.startsWith(n + '手腕')) { mk.add(L + 'Hand'); continue; }
      if (c.startsWith(n + '肩') || c.startsWith(n + '手')) { mk.add(L + 'Arm'); mk.add(L + 'ForeArm'); }
      if (c.startsWith(n + '肘')) mk.add(L + 'ForeArm');
      if (c.startsWith(n + '腿')) mk.add(L + 'Leg');
      if (c.startsWith(n + '膝')) mk.add(L + 'LowerLeg');
      if (c.startsWith(n + '脚跟')) mk.add(L + 'Foot');
    }
  }
  return (m._mask = mk);
}
const E = new THREE.Euler();
function wordsPose(rig, p) {                        // set her joints from joint words (degrees on top of her standing pose)
  const g = (k) => (p[k] || 0) * D, b = rig.b, R = rig.rest;
  const put = (n, x, y, z) => { if (!b[n]) return; E.set(x, y, z, 'XYZ'); b[n].quaternion.copy(R[n].q).multiply(inFrame(rig, tmpQ.setFromEuler(E))); };
  put('AllBody', -g('全身前后'), g('全身转'), -g('全身侧翻')); b.AllBody && b.AllBody.position.copy(R.AllBody.p);
  if (p.下沉 && b.AllBody) b.AllBody.position.add(rig.toParent(new V3(0, -p.下沉 * rig.hipY, 0)));
  put('UpBody', -g('弯腰'), g('腰转'), g('腰歪'));
  put('UpperBody', g('挺胸'), g('胸转'), g('胸歪'));
  if (b.AllHead) b.AllHead.quaternion.copy(R.AllHead.q);
  put('Head', -g('头点'), g('头转'), g('头歪'));
  // weight on one foot: the leg that doesn't carry her eases (knee a little bent, a little forward)
  const w = Math.max(-1, Math.min(1, p.重心 || 0)), easy = w > 0 ? '右' : '左', ew = Math.abs(w);
  for (const n of ['左', '右']) {
    const L = n === '左' ? 'Left' : 'Right', s = rig.sideX[n], e = n === easy ? ew : 0;
    put(L + 'Arm', g(n + '肩前'), s * g(n + '肩扭'), s * g(n + '肩外'));
    put(L + 'ForeArm', g(n + '肘弯'), 0, s * g(n + '肘侧'));
    put(L + 'Hand', g(n + '手腕弯'), s * g(n + '手腕转'), 0);
    put(L + 'Leg', g(n + '腿前') + e * 5 * D, s * g(n + '腿扭') + s * e * 6 * D, s * g(n + '腿外'));
    put(L + 'LowerLeg', -g(n + '膝弯') - e * 12 * D, 0, 0);
    put(L + 'Foot', -g(n + '脚跟抬'), 0, 0);
  }
  if (b.DownBody) b.DownBody.quaternion.copy(R.DownBody.q);
  refresh(rig);
  if (w) {
    // (MMD study: every pose grows from one stance -- her hips moved over the foot that carries her, about 4% of her height,
    //  her pelvis tilted ~9° (that hip up), the other foot resting on its toes, heel lifted. Both feet stay where they stood:
    //  the legs reach for them.)
    const hw = Math.abs(R.LeftLeg.mp.x - R.RightLeg.mp.x) / 2, sL = rig.sideX.左;
    b.AllBody.position.add(rig.toParent(new V3(sL * w * hw * 0.5, -ew * hw * 0.08, 0)));
    const roll = sL * 9 * D * w;
    b.AllBody.quaternion.multiply(inFrame(rig, new Q().setFromAxisAngle(new V3(0, 0, 1), roll)));
    if (b.UpBody) b.UpBody.quaternion.multiply(inFrame(rig, new Q().setFromAxisAngle(new V3(0, 0, 1), -roll * 0.75)));
    refresh(rig);
    for (const n of ['左', '右']) {
      const L = n === '左' ? 'Left' : 'Right'; if (!R[L + 'Foot']) continue;
      const easyLeg = n === easy, heel = (easyLeg ? 35 * ew : 0) * D + g(n + '脚跟抬'), s = rig.sideX[n];
      const tgt = R[L + 'Foot'].mp.clone(); tgt.x *= STANCE;          // (feet a little closer than she was built standing)
      if (easyLeg) tgt.add(rig.facing.clone().multiplyScalar(hw * 0.35 * ew)).add(new V3(-s * hw * 0.2 * ew, rig.footLen * Math.sin(heel) * 0.8, 0));
      legIK(rig, L, tgt, heel);
    }
    refresh(rig);
  }
  // (sitting on a thing: her hips' middle is brought to just above its seat -- the seat's own height and place -- by
  //  as much as 坐到程度 says; her hip joints sit about a thigh's thickness above what she sits on)
  const seatOf = p.坐到 && rig.person && rig.person.chair, sw = Math.max(0, Math.min(1, p.坐到程度 || 0));
  if (seatOf && sw > 0 && b.LeftLeg && b.RightLeg) {
    refresh(rig); const W = rig.person.wrap;
    const hip = W.worldToLocal(b.LeftLeg.getWorldPosition(new V3())).add(W.worldToLocal(b.RightLeg.getWorldPosition(new V3()))).multiplyScalar(0.5);
    // (the seat is given in the chair's own frame; the chair may stand anywhere)
    seatOf.updateMatrixWorld(true);
    if (rig.seatOffset === null) throw Error('身体没有可测量的腿部方块，不能确定座面支撑');
    const s = W.worldToLocal(seatOf.localToWorld(seatOf.userData.sit.clone())), want = new V3(s.x, s.y + rig.seatOffset, s.z);
    b.AllBody.position.add(rig.toParent(want.sub(hip).multiplyScalar(sw))); refresh(rig);
    // (feet flat on the floor in front, the legs bent to fit the seat's height -- 脚着地)
    const fw = Math.max(0, Math.min(1, p.脚着地 || 0)), R = rig.rest;
    if (fw > 0) for (const L of ['Left', 'Right']) {
      const up = b[L + 'Leg'], lo = b[L + 'LowerLeg'], ft = b[L + 'Foot']; if (!up || !lo || !ft) continue;
      const S = W.worldToLocal(up.getWorldPosition(new V3())), a = R[L + 'Leg'].mp.distanceTo(R[L + 'LowerLeg'].mp), fr = R[L + 'Foot'].mp;
      const tgt = new V3(fr.x * 0.55, fr.y, S.z + rig.facing.z * a * 0.95);
      const cur = W.worldToLocal(ft.getWorldPosition(new V3()));
      legIK(rig, L, cur.lerp(tgt, fw), 0); refresh(rig);
    }
  }
  for (const n of ['左', '右']) if (p[n + '手到']) reach(rig, n, p[n + '手到'], p[n + '手到程度'] ?? 1);
}
// a leg reaching for where its foot should be (in her model space): the knee bends forward; the foot flat, or on its toes
function legIK(rig, L, target, heel) {
  const up = rig.b[L + 'Leg'], lo = rig.b[L + 'LowerLeg'], ft = rig.b[L + 'Foot'], R = rig.rest; if (!up || !lo || !ft) return;
  const wrap = rig.person.wrap, S = wrap.worldToLocal(up.getWorldPosition(new V3()));
  const a = R[L + 'Leg'].mp.distanceTo(R[L + 'LowerLeg'].mp), bl = R[L + 'LowerLeg'].mp.distanceTo(R[L + 'Foot'].mp);
  const dir = target.clone().sub(S); let d = dir.length(); dir.normalize(); d = Math.min(a + bl - 0.02, Math.max(Math.abs(a - bl) + 0.05, d));
  const cosA = (a * a + d * d - bl * bl) / (2 * a * d), sinA = Math.sqrt(Math.max(0, 1 - cosA * cosA));
  const s = L === 'Left' ? rig.sideX.左 : rig.sideX.右;
  // (user: "their legs are a bit apart" -- the knees bend forward and a little IN, toward each other, not out)
  const pole = rig.facing.clone().add(new V3(-s * 0.12, 0, 0)).normalize();
  const perp = pole.sub(dir.clone().multiplyScalar(pole.dot(dir))).normalize();
  const E = S.clone().addScaledVector(dir, a * cosA).addScaledVector(perp, a * sinA);
  aimBone(rig, L + 'Leg', E.clone().sub(S)); aimBone(rig, L + 'LowerLeg', S.clone().addScaledVector(dir, d).sub(E));
  const fwdAx = new V3(1, 0, 0).multiplyScalar(-rig.facing.z || 1);
  setModelQ(rig, ft, new Q().setFromAxisAngle(fwdAx, -heel).multiply(R[L + 'Foot'].mq));
}
// hands reaching a spot on her: where it is, from her own head and chest blocks (her front is rig.facing)
function spot(rig, name, n) {
  const s = rig.sideX[n], hb = rig.headBox, cb = rig.chestBox, f = rig.facing.z, b = rig.b;
  const front = (bx, k) => (f < 0 ? bx.min.z : bx.max.z) + f * k;
  const hc = hb.getCenter(new V3()), cc = cb.getCenter(new V3()), hs = hb.getSize(new V3());
  let local, bone;
  switch (name) {
    // (11-05, user: 笑而不语 and 托腮 went through her -- the hand sat right on the face, so the forearm and the big cuff
    //  passed through the face and chest. Now the hand stays a little in front, under the chin / beside the mouth.)
    case '下巴': bone = b.Head; local = new V3(s * 0.6, hb.min.y - hs.y * 0.4, front(hb, 2.4)); break;   // (the wrist; the hand rises from it to the chin)
    case '嘴边': bone = b.Head; local = new V3(s * 1.4, hb.min.y + hs.y * 0.05, front(hb, 3.8)); break;
    case '左脸': bone = b.Head; local = new V3(rig.sideX.左 > 0 ? hb.max.x + 0.4 : hb.min.x - 0.4, hb.min.y + hs.y * 0.3, hc.z + f * hs.z * 0.25); break;
    case '右脸': bone = b.Head; local = new V3(rig.sideX.右 > 0 ? hb.max.x + 0.4 : hb.min.x - 0.4, hb.min.y + hs.y * 0.3, hc.z + f * hs.z * 0.25); break;
    case '头顶': bone = b.Head; local = new V3(s * 1.2, hb.max.y + 0.6, hc.z); break;
    case '胸前': bone = b.UpperBody; local = new V3(s * 1.4, cc.y + 1.5, front(cb, 1.6)); break;
    case '合掌': bone = b.UpperBody; local = new V3(s * 0.35, cc.y + 1, front(cb, 4.5)); break;
    // (hand on her hip -- 叉腰; both hands held together low in front of her -- 身前)
    case '左腰': case '右腰': { const k = name === '左腰' ? rig.sideX.左 : rig.sideX.右, cs = cb.getSize(new V3());
      bone = b.UpBody || b.UpperBody; local = new V3(k * (cs.x / 2 + 0.6), cb.min.y - cs.y * 0.15, cc.z); break; }
    case '身前': { const cs = cb.getSize(new V3()); bone = b.UpBody || b.UpperBody; local = new V3(s * 0.3, cb.min.y - cs.y * 0.25, front(cb, 2.2)); break; }
    // (11-05, user: sitting, "both hands on her knees" -- on top of each knee, a little in front)
    case '左膝': case '右膝': { const L = name === '左膝' ? 'Left' : 'Right'; if (!b[L + 'LowerLeg']) return null;
      bone = b[L + 'LowerLeg']; const o = rig.rest[L + 'LowerLeg'].mp; local = new V3(o.x, o.y + 1.3, o.z + f * 0.4); break; }
    // (11-05, the book: where its left / right edge is held -- the book itself says, and while a page turns the right hand's
    //  spot is that page's edge, so the hand turns it)
    case '书左': case '书右': { const bk = rig.person && rig.person.book; return bk ? bk.userData.spot(name) : null; }
    // (11-05, a thing out in the world that she takes or puts down -- the page says where: rig.person.handleSpot())
    case '物件': return rig.person && rig.person.handleSpot ? rig.person.handleSpot() : null;
    // (11-05, two together: a point the page gives for this pair -- where two hands meet, a partner's back, ...)
    case '对方': return rig.person && rig.person.pairSpot ? rig.person.pairSpot(n) : null;
    case '地面': { const wq = rig.person.wrap.getWorldQuaternion(new Q());
      const w = rig.b.AllBody.getWorldPosition(new V3()).add(new V3(s * hs.y * 0.5, 0, f * hs.y * 0.4).applyQuaternion(wq)); w.y = 0.8; return w; }
    default: return null;
  }
  // (a point given where it is when she stands at rest -> where that point is now, carried by its bone)
  const key = Object.keys(b).find(k => b[k] === bone);
  return local.applyMatrix4(new THREE.Matrix4().copy(rig.restMat[key]).invert()).applyMatrix4(bone.matrixWorld);
}
function reach(rig, n, where, w) {
  if (!(w > 0)) return;
  const L = n === '左' ? 'Left' : 'Right', sh = rig.b[L + 'Arm'], el = rig.b[L + 'ForeArm']; if (!sh || !el) return;
  const T = spot(rig, where, n); if (!T) return;
  const wq = rig.person.wrap.getWorldQuaternion(new Q()), iwq = wq.clone().invert();
  const S = sh.getWorldPosition(new V3()), a = rig.arm.a, bl = rig.arm.b;
  const dir = T.clone().sub(S); let d = dir.length(); dir.normalize(); d = Math.min(a + bl - 0.05, Math.max(Math.abs(a - bl) + 0.05, d));
  const cosA = (a * a + d * d - bl * bl) / (2 * a * d), sinA = Math.sqrt(Math.max(0, 1 - cosA * cosA));
  // the elbow bends the natural way: down and out to her side, a little back
  const hint = new V3(rig.sideX[n] * 0.6, -1, -rig.facing.z * 0.4).applyQuaternion(wq).normalize();
  const perp = hint.sub(dir.clone().multiplyScalar(hint.dot(dir))).normalize();
  const Ew = S.clone().addScaledVector(dir, a * cosA).addScaledVector(perp, a * sinA);
  const fkS = sh.quaternion.clone(), fkE = el.quaternion.clone();
  rig._wq = iwq;
  aimBone(rig, L + 'Arm', Ew.clone().sub(S).applyQuaternion(iwq));
  aimBone(rig, L + 'ForeArm', S.clone().addScaledVector(dir, d).sub(Ew).applyQuaternion(iwq));
  if (w < 1) { const ikS = sh.quaternion.clone(), ikE = el.quaternion.clone(); sh.quaternion.slerpQuaternions(fkS, ikS, w); el.quaternion.slerpQuaternions(fkE, ikE, w); sh.updateWorldMatrix(false, true); }
}

// The keyboard targets are fingertip contacts in WORLD units, never wrist targets.
// Current block bodies expose their palm on the Hand bone; other importers need a hand adapter.
export function keyboardFinger(rig, side) {
  const L = side === 'left' ? 'Left' : 'Right', hand = rig.b[L + 'Hand'];
  const cache = rig.keyboardFingers ||= {};
  if (!cache[L]) {
    const own = hand?.userData.own;
    if (!own?.length) throw Error('身体没有可核验的手掌几何');
    const bb = new THREE.Box3();
    for (const e of own) {
      const o = new V3(...(e.origin || [0, 0, 0]));
      const q = new Q().setFromEuler(new THREE.Euler(...(e.rotation || [0, 0, 0]).map(v => v * D), 'ZYX'));
      for (const x of [e.from[0], e.to[0]]) for (const y of [e.from[1], e.to[1]]) for (const z of [e.from[2], e.to[2]])
        bb.expandByPoint(new V3(x, y, z).sub(o).applyQuaternion(q).add(o));
    }
    // Distal, lower edge after the palm turns horizontal. All four current palms are cuboids.
    cache[L] = new V3((bb.min.x + bb.max.x) / 2, bb.min.y, bb.max.z).applyMatrix4(rig.restInv[L + 'Hand']);
  }
  hand.updateWorldMatrix(true, false);
  return hand.localToWorld(cache[L].clone());
}
function keyboardHands(rig, now, progress = 1) {
  const targets = typeof rig.person.deskHands === 'function' ? rig.person.deskHands() : rig.person.deskHands;
  if (!targets) return;
  const W = rig.person.wrap, wq = W.getWorldQuaternion(new Q()), iwq = wq.clone().invert();
  const scale = W.getWorldScale(new V3()).x;
  rig._wq = iwq;
  for (const [side, L, word, offset] of [['left', 'Left', '左', 0], ['right', 'Right', '右', Math.PI]]) {
    if (!targets[side]?.isVector3) continue;
    keyboardFinger(rig, side);
    const sh = rig.b[L + 'Arm'], el = rig.b[L + 'ForeArm'], hand = rig.b[L + 'Hand'];
    // Lift beside the body, reach above the desk, then lower onto the keys.
    // Reverse the same Cartesian path when standing; a wrist rotation blend swept through the desk edge.
    const lift = smooth(progress / 0.2), reach = smooth((progress - 0.7) / 0.2), lower = smooth((progress - 0.9) / 0.1);
    const hq = rig.rest[L + 'Hand'].mq.clone().slerp(new Q().setFromAxisAngle(new V3(1, 0, 0), -rig.facing.z * Math.PI / 2).multiply(rig.rest[L + 'Hand'].mq), lift);
    const tip = targets[side].clone();
    // Alternate very small taps above the key plane, without ever pushing fingers below it.
    tip.y += (0.5 - 0.5 * Math.cos(now * 12 + offset)) * rig.hipY * scale * 0.006;
    const S = sh.getWorldPosition(new V3());
    const wristTarget = tip.sub(rig.keyboardFingers[L].clone().applyQuaternion(hq).applyQuaternion(wq).multiplyScalar(scale));
    wristTarget.y += (1 - lower) * rig.hipY * scale * 0.35;
    const rest = rig.rest[L + 'Hand'].mp.clone().sub(rig.rest[L + 'Arm'].mp);
    const home = new V3(rig.sideX[word] * rig.hipY * 0.25, -rig.hipY * 0.12, rig.facing.z * rig.hipY * 0.3);
    const wrist = S.clone().add(rest.lerp(home, lift).applyQuaternion(wq).multiplyScalar(scale)).lerp(wristTarget, reach);
    const a = rig.rest[L + 'Arm'].mp.distanceTo(rig.rest[L + 'ForeArm'].mp) * scale;
    const b = rig.rest[L + 'ForeArm'].mp.distanceTo(rig.rest[L + 'Hand'].mp) * scale;
    const dir = wrist.sub(S), length = dir.length(), d = Math.max(Math.abs(a - b) + 0.001, Math.min(a + b - 0.001, length));
    dir.normalize();
    const cos = (a * a + d * d - b * b) / (2 * a * d), sin = Math.sqrt(Math.max(0, 1 - cos * cos));
    const pole = new V3(rig.sideX[word] * 1.4, -1, -rig.facing.z).applyQuaternion(wq);
    pole.addScaledVector(dir, -pole.dot(dir)).normalize();
    const elbow = S.clone().addScaledVector(dir, a * cos).addScaledVector(pole, a * sin);
    aimBone(rig, L + 'Arm', elbow.clone().sub(S).applyQuaternion(iwq));
    aimBone(rig, L + 'ForeArm', S.clone().addScaledVector(dir, d).sub(elbow).applyQuaternion(iwq));
    setModelQ(rig, hand, hq);
    refresh(rig);
  }
}

// ---------------------------------------------------------------- 2) clips from the motion library
// (2026-11-05: more than one library -- the Quaternius library (a skeleton played through its joints) and motion capture
//  turned into "world" clips (every joint's place and turn per frame, see bvh_to_clips.py). A motion names its library
//  with lib:; the default is the Quaternius one.)
const LIBS = {}; let LIB = null, SRC = {}, srcTop = null, S0 = {}, STAND0 = {};
const TORSO = ['DEF-hips', 'DEF-spine.001', 'DEF-spine.002', 'DEF-spine.003', 'DEF-neck', 'DEF-head'];
let FACE = new Q(), FACEi = new Q();
function useLib(name) { const l = LIBS[name || 'ual'] || LIBS.ual; LIB = l; S0 = l.S0; STAND0 = l.STAND0; SRC = l.SRC || {}; srcTop = l.top || null; }
export async function loadLibrary(url, name = 'ual') {
  const data = await (await fetch(url)).json();
  if (data.format === 'world') { LIBS[name] = { kind: 'world', clips: data.clips, S0: {}, STAND0: {}, cur: {} }; return Object.keys(data.clips); }
  LIBS[name] = { kind: 'tree', clips: data.clips, bones: data.bones, SRC: {}, top: new THREE.Group(), S0: {}, STAND0: {} };
  useLib(name);
  for (const bn of LIB.bones) {
    const o = new THREE.Object3D(); o.position.fromArray(bn.t); o.quaternion.fromArray(bn.r); o.scale.fromArray(bn.s);
    o.userData.rq = o.quaternion.clone(); o.userData.rp = o.position.clone();
    SRC[bn.name] = o; (bn.parent && SRC[bn.parent] ? SRC[bn.parent] : srcTop).add(o);
  }
  srcTop.updateMatrixWorld(true);
  for (const n in SRC) S0[n] = { q: SRC[n].getWorldQuaternion(new Q()), p: SRC[n].getWorldPosition(new V3()) };
  // (user: "why does she walk with her head down?" -- the library body stands with its chest bent ~16° and head ~13° down,
  // while ours stand straight. So the body and head are measured from how the library body STANDS (its idle, averaged),
  // not from its bind pose: standing still she is upright as she was made; walking and running add only the lean they have
  // beyond standing.)
  const STAND = LIB.clips.Idle_Loop ? 'Idle_Loop' : null;
  if (STAND) {
    const c = LIB.clips[STAND], N = 24, acc = {}, pos = new V3();
    for (let k = 0; k < N; k++) {
      srcPose(STAND, (k / N) * c.duration, true);
      for (const n of TORSO) { const q = swq(n); if (!acc[n]) acc[n] = new THREE.Vector4();
        const a = acc[n]; if (a.x * q.x + a.y * q.y + a.z * q.z + a.w * q.w < 0) q.set(-q.x, -q.y, -q.z, -q.w);
        a.x += q.x; a.y += q.y; a.z += q.z; a.w += q.w; }
      pos.add(swp('DEF-hips'));
    }
    for (const n of TORSO) { const a = acc[n]; STAND0[n] = new Q(a.x, a.y, a.z, a.w).normalize(); }
    STAND0.hips = pos.divideScalar(N);
  }
  return Object.keys(LIB.clips);
}
const swq = (n) => LIB.kind === 'world' ? LIB.cur[n].q.clone() : SRC[n].getWorldQuaternion(new Q());
const swp = (n) => LIB.kind === 'world' ? LIB.cur[n].p.clone() : SRC[n].getWorldPosition(new V3());
function srcPose(clip, t, loop) {
  const c = LIB.clips[clip], span = c.frames - 1;
  let f = t * c.fps; f = loop ? f % span : Math.min(f, span - 1e-4);
  const i = Math.floor(f), k = f - i, qa = new Q(), qb = new Q(), va = new V3(), vb = new V3();
  if (LIB.kind === 'world') {
    // (each clip carries its own standing reference: the start of a gesture, or the average of a loop)
    if (!c._S0) { c._S0 = {}; c._ST = {}; for (const r in c.ref) { c._S0[r] = { q: new Q().fromArray(c.ref[r].q), p: new V3().fromArray(c.ref[r].p) }; c._ST[r] = c._S0[r].q; }
      c._ST.hips = c._S0['DEF-hips'].p; }
    LIB.S0 = S0 = c._S0; LIB.STAND0 = STAND0 = c._ST;
    // (11-05, user: "the tail isn't smooth any more" -- after the walk was slowed down, each captured frame lasts several of
    //  ours, and going straight from one to the next turned a little corner at every frame: a small judder in her hips that
    //  the long tail swung out. Now the frames are joined by a smooth curve (a quadratic B-spline: three frames weighed
    //  together, no corners), which also smooths a little capture noise.)
    const g = f + 0.5, j = Math.floor(g), u = g - j;
    const w0 = (1 - u) * (1 - u) / 2, w1 = (-2 * u * u + 2 * u + 1) / 2, w2 = u * u / 2;
    for (const r in c.tracks) {
      const tr = c.tracks[r], cur = LIB.cur[r] || (LIB.cur[r] = { q: new Q(), p: new V3() });
      // (a captured loop's last frame is only nearly its first: at the seam her hips turned back for one frame and the
      //  tail flicked. Once per clip, a loop's frames are evened out: the difference between its last and first frame is
      //  spread over the whole loop -- turns and height -- so the last frame is exactly the first again.)
      if (!tr._q) {
        const n = tr.q.length - 1, L = Math.min(span, n), q0 = new Q().fromArray(tr.q[0]), seam = q0.clone().multiply(new Q().fromArray(tr.q[L]).invert());
        const dy = tr.p[L][1] - tr.p[0][1], tmp = new Q(), prev = new Q();
        tr._q = tr.q.map((a, x) => { const q = new Q().fromArray(a); if (loop) q.premultiply(tmp.identity().slerp(seam, Math.min(1, x / L)));
          if (x && prev.dot(q) < 0) q.set(-q.x, -q.y, -q.z, -q.w); prev.copy(q); return q; });
        tr._p = tr.p.map((a, x) => new V3(a[0], a[1] - (loop ? dy * Math.min(1, x / L) : 0), a[2]));
        tr._drift = tr._p[L].clone().sub(tr._p[0]); tr._n = n; tr._L = L;
      }
      // (round a loop's ends: the frame from the other end -- turned the same, moved on or back by one loop's travel)
      const n = tr._n, L = tr._L;
      const idx = (x) => loop ? (x < 0 ? x + L : x > L ? x - L : x) : Math.max(0, Math.min(n, x));
      const qs = [j - 1, j, j + 1].map(x => tr._q[Math.min(idx(x), n)]), ws = [w0, w1, w2];
      cur.q.set(0, 0, 0, 0);
      qs.forEach((q, m) => { const sg = qs[0].dot(q) < 0 ? -ws[m] : ws[m]; cur.q.x += q.x * sg; cur.q.y += q.y * sg; cur.q.z += q.z * sg; cur.q.w += q.w * sg; });
      cur.q.normalize();
      cur.p.set(0, 0, 0);
      [j - 1, j, j + 1].forEach((x, m) => { const ix = idx(x); vb.copy(tr._p[Math.min(ix, n)]);
        if (loop && x < 0) vb.sub(tr._drift); else if (loop && x > L) vb.add(tr._drift);
        cur.p.addScaledVector(vb, ws[m]); });
    }
    return f / span;
  }
  for (const n in SRC) {
    const o = SRC[n], tr = c.tracks[n];
    // (a track may hold fewer frames than the clip -- a joint that stops moving early)
    if (tr && tr.r && tr.r.length) { const n = tr.r.length - 1; qa.fromArray(tr.r[Math.min(i, n)]); qb.fromArray(tr.r[Math.min(i + 1, n)]); o.quaternion.slerpQuaternions(qa, qb, k); } else o.quaternion.copy(o.userData.rq);
    if (tr && tr.t && tr.t.length) { const n = tr.t.length - 1; o.position.fromArray(tr.t[Math.min(i, n)]).lerp(vb.fromArray(tr.t[Math.min(i + 1, n)]), k); } else o.position.copy(o.userData.rp);
  }
  srcTop.updateMatrixWorld(true);
  return f / span;
}
function libFacing(rig) {                           // turn the library body to face the way she faces
  const sL = Math.sign(S0['DEF-thigh.L'].p.x - S0['DEF-thigh.R'].p.x), ours = Math.sign(rig.rest.LeftLeg.mp.x - rig.rest.RightLeg.mp.x);
  FACE = sL === ours ? new Q() : new Q().setFromAxisAngle(new V3(0, 1, 0), Math.PI); FACEi = FACE.clone().invert();
}
const turned = (n) => FACE.clone().multiply(swq(n).multiply((STAND0[n] || S0[n].q).clone().invert())).multiply(FACEi);
const LIBMAP = { arm: [['LeftArm', 'DEF-upper_arm.L', 'DEF-forearm.L'], ['LeftForeArm', 'DEF-forearm.L', 'DEF-hand.L'],
                       ['RightArm', 'DEF-upper_arm.R', 'DEF-forearm.R'], ['RightForeArm', 'DEF-forearm.R', 'DEF-hand.R']],
                 leg: [['LeftLeg', 'DEF-thigh.L', 'DEF-shin.L'], ['LeftLowerLeg', 'DEF-shin.L', 'DEF-foot.L'],
                       ['RightLeg', 'DEF-thigh.R', 'DEF-shin.R'], ['RightLowerLeg', 'DEF-shin.R', 'DEF-foot.R']] };
function libPose(rig, m, t) {
  useLib(m.lib);
  const c = LIB.clips[m.clip], loop = m.loop !== false && /_Loop$/.test(m.clip);
  const phase = srcPose(m.clip, t, loop);             // (first: a motion-capture clip brings its own standing reference)
  libFacing(rig);
  const scale = rig.hipY / S0['DEF-hips'].p.y;
  if (loop && (!c.drift || !c.mid)) { loopTravel(m.clip, c); srcPose(m.clip, t, true); }
  const b = rig.b, R = rig.rest;
  // body: the hips turn and sink/rise like the library's (any travel over a loop taken out: she walks on the spot here)
  const move = swp('DEF-hips').sub(STAND0.hips || S0['DEF-hips'].p); if (loop && c.drift) move.sub(c.drift.clone().multiplyScalar(phase));
  // (11-05: a captured walk's standing reference is the middle of its loop -- half its travel ahead of where the loop
  //  starts -- so her body was drawn half a loop's travel (~17 units) behind where she was. Only seen on changing from
  //  walking to standing: the body slid that far in a moment -- "it shoots across". The hips' middle over the loop, with
  //  the travel taken out, is now where she is.)
  if (loop && c.mid) { move.x -= c.mid.x; move.z -= c.mid.z; }
  move.applyQuaternion(FACE).multiplyScalar(scale);
  if (m.noTravel) { move.x = 0; move.z = 0; }
  // (user: "we don't need big movements -- elegant, ladylike": 幅度 scales how much the body sways, sinks and turns)
  const amp = (m.style && m.style.幅度) ?? 1, tq = (n) => amp === 1 ? turned(n) : new Q().slerp(turned(n), amp);
  b.AllBody.position.copy(R.AllBody.p).add(rig.toParent(move.multiplyScalar(amp)));
  setModelQ(rig, b.AllBody, tq('DEF-hips').multiply(R.AllBody.mq));
  if (b.UpBody) setModelQ(rig, b.UpBody, tq('DEF-spine.002').multiply(R.UpBody.mq));
  if (b.UpperBody) setModelQ(rig, b.UpperBody, tq('DEF-spine.003').multiply(R.UpperBody.mq));
  if (b.AllHead) { b.AllHead.quaternion.copy(R.AllHead.q); b.AllHead.updateWorldMatrix(false, false); }
  if (b.Head) setModelQ(rig, b.Head, tq('DEF-head').multiply(R.Head.mq));
  // (YSM study: walking, the chest is held out 2-5°)
  const st0 = m.style || {}, fwdAx0 = new V3(1, 0, 0).multiplyScalar(-rig.facing.z || 1);
  if (st0.挺胸 && b.UpperBody) { setModelQ(rig, b.UpperBody, new Q().setFromAxisAngle(fwdAx0, st0.挺胸 * D).multiply(modelQ(rig, b.UpperBody, new Q())));
    for (const n of ['AllHead', 'Head']) if (b[n]) b[n].updateWorldMatrix(false, false); }
  if (b.DownBody) { b.DownBody.quaternion.copy(R.DownBody.q); b.DownBody.updateWorldMatrix(false, false); }
  // arms and legs: point the way the library's point (arms held a little out from her sides, past her skirt and sleeves)
  // (user: "her walk isn't ladylike at all" -- a walking style shapes the library's walk: shorter steps, feet onto one line,
  // arms close with a small swing and soft elbows, hips that sway over the foot she stands on. Numbers, so each member can
  // have her own way of walking.)
  const st = m.style || {}, fwdAx = new V3(1, 0, 0).multiplyScalar(-rig.facing.z || 1);   // (turning about this tips a limb forward)
  const out = (st.胳膊离身 ?? m.out ?? 10) * D;
  const DOWNV = new V3(0, -1, 0), legDirs = {}, f = rig.facing.z || -1;
  // each limb as a pair: the upper part is shaped by the style (less swing, held out or drawn in, a thigh never forward past
  // 大腿最多 -- v2.7's rule, so it stays under the skirt); the lower part keeps the library's bend at the elbow or knee
  // (user: v2.7's motions on the new body were stiff -- the bends and their timing come from the library now)
  for (const [up, low] of [[0, 1], [2, 3], [4, 5], [6, 7]]) {
    const all = [...LIBMAP.arm, ...LIBMAP.leg], [oU, aU, zU] = all[up], [oL, aL, zL] = all[low];
    const uS = swp(zU).sub(swp(aU)).applyQuaternion(FACE).normalize(), lS = swp(zL).sub(swp(aL)).applyQuaternion(FACE).normalize();
    const s = oU.startsWith('Left') ? rig.sideX.左 : rig.sideX.右, isArm = /Arm$/.test(oU);
    const u = uS.clone(), k = isArm ? (st.摆臂 ?? 1) : (st.步幅 ?? 1);
    if (k !== 1) { const q = new Q().setFromUnitVectors(DOWNV, u); u.copy(DOWNV).applyQuaternion(new Q().slerp(q, k)); }      // (less swing)
    if (isArm) u.applyAxisAngle(new V3(0, 0, 1), s * out);
    else {
      if (st.脚往里) u.applyAxisAngle(new V3(0, 0, 1), -s * st.脚往里 * D);                     // (toward her middle line)
      const mf = (st.大腿最多 ?? 0) * D, fa = Math.atan2(u.z * f, -u.y);
      if (mf && fa > mf) { const r = Math.hypot(u.y, u.z); u.set(u.x, -Math.cos(mf) * r, f * Math.sin(mf) * r); }
      legDirs[s] = u.clone();
    }
    const bend = new Q().setFromUnitVectors(uS, lS);
    const l = u.clone().applyQuaternion(new Q().slerp(bend, isArm ? (st.肘随库 ?? 1) : 1));
    if (isArm && st.小臂弯) l.applyAxisAngle(fwdAx, st.小臂弯 * D);
    aimBone(rig, oU, u);
    // (YSM study: the arms turned in along themselves, palms toward the back -- the forearms come in toward her front)
    if (isArm && st.胳膊内拧) { const tw = -s * st.胳膊内拧 * D, ua = u.clone().normalize();
      setModelQ(rig, b[oU], new Q().setFromAxisAngle(ua, tw).multiply(modelQ(rig, b[oU], new Q()))); l.applyAxisAngle(ua, tw); }
    aimBone(rig, oL, l);
    const hand = oL.replace('ForeArm', 'Hand').replace('LowerLeg', 'Foot');
    if (b[hand]) { b[hand].quaternion.copy(R[hand].q); b[hand].updateWorldMatrix(false, false); }
  }
  // hips: they turn a little toward the leg in front, and sway over the leg that carries her (the straighter one)
  if (st.扭胯 && legDirs[1] && legDirs[-1]) {
    const fw = (d) => d.z * f;                    // (how far forward a thigh points)
    const kTurn = Math.max(-1, Math.min(1, (fw(legDirs[rig.sideX.左]) - fw(legDirs[rig.sideX.右])) * 2.5));
    const wl = 1 - Math.min(1, Math.abs(fw(legDirs[rig.sideX.左])) * 3), wr = 1 - Math.min(1, Math.abs(fw(legDirs[rig.sideX.右])) * 3);
    const lean = (wl - wr) / Math.max(0.2, wl + wr);                      // (+: over her left foot)
    const yaw = st.扭胯 * D * kTurn * (rig.sideX.左 < 0 ? 1 : -1);
    b.AllBody.position.add(rig.toParent(new V3(lean * rig.sideX.左 * (st.重心 ?? 0.35) * rig.hipY / 24.6, 0, 0)));
    b.AllBody.quaternion.multiply(inFrame(rig, new Q().setFromEuler(new THREE.Euler(0, yaw, -lean * rig.sideX.左 * st.扭胯 * 0.5 * D))));
    if (b.UpBody) b.UpBody.quaternion.multiply(inFrame(rig, new Q().setFromEuler(new THREE.Euler(0, -yaw * 1.3, lean * rig.sideX.左 * st.扭胯 * 0.6 * D))));
    refresh(rig);
  }
  // (YSM study: walking and running, the head stays steady -- however the body turns, it turns back and looks ahead)
  if (st.头稳 && b.Head) {
    const now = modelQ(rig, b.Head, new Q()), keep = R.Head.mq.clone().multiply(new Q().setFromAxisAngle(fwdAx, (st.头低 ?? 2) * D * -1));
    setModelQ(rig, b.Head, now.slerp(keep, st.头稳));
  }
}

// ---------------------------------------------------------------- 2b) walking as v2.7 did it (user: "go by the motions we
// passed at the start") -- the legs from the library's walk (a thigh never swings forward past maxFwd, so it stays under the
// skirt; the knee keeps the library's bend), the body bobbing half as much as the library's; arms, body and head by hand:
// each arm swings against the leg on its side, elbows a little bent, arms held out from her sides; the upper body turns a
// little with the steps and the head turns back against it.
function gaitPose(rig, m, t) {
  useLib(m.lib);
  const c = LIB.clips[m.clip], f = rig.facing.z || -1; libFacing(rig);
  if (!c.fz) {                                      // (how far forward the library's thighs go, measured once)
    let lo = 1, hi = -1;
    for (let i = 0; i < c.frames - 1; i++) { srcPose(m.clip, i / c.fps, true); for (const L of ['L', 'R']) { const z = legFwdSrc(L, f); lo = Math.min(lo, z); hi = Math.max(hi, z); } }
    c.fz = [lo, hi];
  }
  const phase = srcPose(m.clip, t, true), scale = rig.hipY / S0['DEF-hips'].p.y, b = rig.b, R = rig.rest;
  b.AllBody.quaternion.copy(R.AllBody.q);
  b.AllBody.position.copy(R.AllBody.p).add(rig.toParent(new V3(0, (swp('DEF-hips').y - (STAND0.hips || S0['DEF-hips'].p).y) * scale * (m.bob ?? 0.5), 0)));
  for (const n of ['UpBody', 'UpperBody', 'AllHead', 'Head', 'DownBody']) if (b[n]) b[n].quaternion.copy(R[n].q);
  refresh(rig);
  const fwd = {}, maxF = (m.maxFwd ?? 30) * D;
  for (const n of ['左', '右']) {
    const s = rig.sideX[n], L = n === '左' ? 'L' : 'R', our = n === '左' ? 'Left' : 'Right';
    const th = swp(`DEF-shin.${L}`).sub(swp(`DEF-thigh.${L}`)).applyQuaternion(FACE).normalize();
    const sh = swp(`DEF-foot.${L}`).sub(swp(`DEF-shin.${L}`)).applyQuaternion(FACE).normalize();
    const dir = th.clone(), fa = Math.atan2(dir.z * f, -dir.y);
    if (fa > maxF) { const r = Math.hypot(dir.y, dir.z); dir.set(dir.x, -Math.cos(maxF) * r, f * Math.sin(maxF) * r); }
    aimBone(rig, our + 'Leg', dir);
    aimBone(rig, our + 'LowerLeg', dir.clone().applyQuaternion(new Q().setFromUnitVectors(th, sh)));
    if (b[our + 'Foot']) { b[our + 'Foot'].quaternion.copy(R[our + 'Foot'].q); b[our + 'Foot'].updateWorldMatrix(false, false); }
    fwd[n] = ((legFwdSrc(L, f) - c.fz[0]) / (c.fz[1] - c.fz[0])) * 2 - 1;     // (-1 back .. 1 forward)
  }
  const p = phase * Math.PI * 2, put = (n, x, y, z) => { if (!b[n]) return; E.set(x, y, z, 'XYZ'); b[n].quaternion.copy(R[n].q).multiply(inFrame(rig, tmpQ.setFromEuler(E))); };
  for (const n of ['左', '右']) {
    const s = rig.sideX[n], our = n === '左' ? 'Left' : 'Right';
    put(our + 'Arm', -fwd[n] * (m.arm ?? 20) * D, 0, s * ((m.out ?? 24) * D - rig.armOut));   // (leg forward -> arm back)
    put(our + 'ForeArm', (m.elbow ?? 14) * D, 0, s * (m.out ?? 24) * 0.4 * D);
  }
  put('UpBody', 0, Math.sin(p) * (m.twist ?? 4) * D, 0);
  put('Head', -(m.lean ?? 0.25) * 6 * D, -Math.sin(p) * 3 * D, 0);
  refresh(rig);
}
// (how far forward a library thigh points, in her own front direction f)
const legFwdSrc = (L, f) => swp(`DEF-shin.${L}`).sub(swp(`DEF-thigh.${L}`)).applyQuaternion(FACE).normalize().z * f;

// ---------------------------------------------------------------- 2c) a moment behind (user: "the old motions on the new body
// are stiff") -- as the YSM bodies do it: each of these joints follows where the motion puts it through a damped spring
// ("second-order follow": how quickly it catches up, and how much it settles past and back). Arms come a little after the
// body, the head after the chest; a stop ends softly instead of dead. Two numbers a joint, so they can be tuned per member.
// (the head is left out: YSM study -- walking and running, the head stays steady, it isn't left swinging behind)
export const SOFT = { UpperBody: [3.2, 0.8], LeftArm: [2.2, 0.55], RightArm: [2.2, 0.55], LeftForeArm: [2.8, 0.5], RightForeArm: [2.8, 0.5] };
const MAXLAG = 28 * D;
function soften(rig, now) {
  const dt = rig._lastNow === undefined ? 0 : now - rig._lastNow; rig._lastNow = now;
  const soft = rig.soft || (rig.soft = {}), table = rig.softness || SOFT;
  for (const n in table) {
    const bone = rig.b[n]; if (!bone) continue;
    const target = bone.quaternion; let s = soft[n];
    if (!s || dt < 0 || dt > 0.25) { soft[n] = { q: target.clone(), v: new V3() }; continue; }       // (a jump in time: start afresh)
    if (dt === 0) { bone.quaternion.copy(s.q); continue; }
    const [fq, z] = table[n], w = 2 * Math.PI * fq, h = Math.min(dt, 1 / 30);
    const e = target.clone().multiply(s.q.clone().invert()); if (e.w < 0) e.set(-e.x, -e.y, -e.z, -e.w);
    const ang = 2 * Math.acos(Math.min(1, e.w)), sn = Math.sqrt(Math.max(0, 1 - e.w * e.w));
    if (sn > 1e-6) s.v.addScaledVector(tv.set(e.x / sn, e.y / sn, e.z / sn), ang * w * w * h);
    s.v.multiplyScalar(Math.max(0, 1 - 2 * z * w * h));
    const step = s.v.length() * h;
    if (step > 1e-7) s.q.premultiply(tmpQ.setFromAxisAngle(tv2.copy(s.v).normalize(), step));
    const lag = s.q.angleTo(target); if (lag > MAXLAG) s.q.rotateTowards(target, lag - MAXLAG);   // (never far behind)
    bone.quaternion.copy(s.q);
  }
}

// ---------------------------------------------------------------- 3) layers: base + one action
// a motion: { kind: 'words', len, keys, loop?, hold? } or { kind: 'lib', clip, loop?, mask: 'all'|'upper', then?, out? }
const FADE = 0.3;
function evalInto(rig, m, t) {                      // pose her by one motion; returns the joints' turns it gave
  t = Math.max(0, t);                               // (if the clock was set back, start from the beginning)
  rig.b.AllBody.parent.updateWorldMatrix(true, false);
  rig._wq = rig.person.wrap.getWorldQuaternion(new Q()).invert();
  if (m.kind === 'lib') libPose(rig, m, t * (m.rate || 1));      // (rate: played slower -- user: "the walk is as fast as a run")
  else if (m.kind === 'gait') gaitPose(rig, m, t);
  else { let tt = m.loop ? t % m.len : Math.min(t, m.len); wordsPose(rig, wordsAt(m, tt)); }
  const snap = {}; for (const n in rig.b) snap[n] = rig.b[n].quaternion.clone();
  snap.__pos = rig.b.AllBody.position.clone();
  return snap;
}
function maskOf(m) { return m.kind === 'lib' ? (m.mask === 'upper' ? UPPER : null) : wordsMask(m); }
export function play(rig, name, lib, now) {          // start a motion by name from the given library of motions
  const m = lib[name]; if (!m) return false;
  if (m.layer === 'up') {                           // (the hands' own layer -- see update)
    const cur = rig.layers.up; rig.layers.up = { m, name, t0: now, w0: cur && !cur.ending ? cur.w || 0 : 0, start: now, ending: false };
    return true;
  }
  if (m.layer === 'base') {
    if (rig.layers.base && rig.layers.base.m === m) return true;
    rig.layers.prev = rig.layers.base; rig.layers.base = { m, name, t0: now, fadeFrom: now };
  } else {
    const cur = rig.layers.act;
    // (11-05, user: "now and then things are out of place" -- one action straight after another jumped in a single frame:
    //  her hand moved ~10 units at once. Now the pose she is in right then is kept, and the new one is faded in from it.)
    if (cur) { const q = {}; for (const n in rig.b) q[n] = rig.b[n].quaternion.clone();
      rig.layers.from = { q, pos: rig.b.AllBody.position.clone(), at: now }; }
    rig.layers.act = { m, name, t0: now, w0: cur ? cur.w : 0, start: now, ending: false };
  }
  return true;
}
export function stop(rig, now) { const a = rig.layers.act; if (a && !a.ending) { a.ending = true; a.endAt = now; } }
export function stopUp(rig, now) { const u = rig.layers.up; if (u && !u.ending) { u.ending = true; u.endAt = now; } }
// (11-17) Stiff things hung from her waist in front of her thighs (Codex's chains) were carried by her body alone: sat down,
//  her thighs came up through them, and the tassel went into the chair. Each now turns forward with the thigh nearer it,
//  by as much as that thigh has come forward beyond it, and then a little further while it still cuts into her leg -- so it
//  lies on her lap. Leaning or lying down turns both alike and leaves it as it was; hair, cloth and tails keep their springs.
function lapDrape(rig) {
  if (!rig.hangers?.length) return;
  if (!rig.lap) {
    const parts = rig.person.motionParts ||= visibleMotionParts(rig.person);
    const under = (bone, top) => { for (let n = bone; n; n = n.parent) if (n === top) return true; return false; };
    rig.lap = rig.hangers.map(h => ({ ...h, parts: parts.filter(p => p.bone === h.bone),
      leg: parts.filter(p => ['leg', 'foot'].includes(p.role) && under(p.bone, rig.b[h.side + 'Leg'])) }))
      .filter(h => h.parts.length && h.leg.length && h.parts.every(p => p.role === 'accessory' && !isSoftPart(p)));
  }
  if (!rig.lap.length) return;
  const W = rig.person.wrap, f = rig.facing.z, wq = W.getWorldQuaternion(new Q()).invert(), R = rig.rest;
  const pitch = d => Math.atan2(d.z * f, -d.y), axis = new V3(-f, 0, 0), tol = rig.hipY * 0.001;
  for (const h of rig.lap) {
    const bone = h.bone, leg = rig.b[h.side + 'Leg'];
    bone.quaternion.copy(h.q); bone.parent.updateWorldMatrix(true, false); bone.updateWorldMatrix(false, true);
    const thigh = rig.b[h.side + 'LowerLeg'].getWorldPosition(new V3()).sub(leg.getWorldPosition(new V3())).applyQuaternion(wq);
    const now = wq.clone().multiply(bone.getWorldQuaternion(new Q()));
    const hang = h.down.clone().applyQuaternion(now.clone().multiply(h.mq.clone().invert()));
    const turn = Math.min(120 * D, (pitch(thigh) - pitch(R[h.side + 'LowerLeg'].mp.clone().sub(R[h.side + 'Leg'].mp))) - (pitch(hang) - pitch(h.down)));
    if (!(turn > 0)) continue;
    const parent = wq.clone().multiply(bone.parent.getWorldQuaternion(new Q())).invert();
    const put = a => { bone.quaternion.copy(parent).multiply(new Q().setFromAxisAngle(axis, a)).multiply(now); bone.updateWorldMatrix(false, true); };
    leg.updateWorldMatrix(false, true);
    const cuts = () => h.parts.some(p => { const a = bodyBox(p); return h.leg.some(q => penetration(a, bodyBox(q)) > tol); });
    put(turn);
    for (let extra = 2; extra <= 40 && cuts(); extra += 2) put(turn + extra * D);
  }
}
export function update(rig, now, lib) {
  const L = rig.layers; if (!L.base) return null;
  // the base, cross-faded from the one before
  const base = evalInto(rig, L.base.m, now - L.base.t0);
  const fb = L.prev ? smooth((now - L.base.fadeFrom) / FADE) : 1;
  if (L.prev && fb < 1) {
    const prev = evalInto(rig, L.prev.m, now - L.prev.t0);
    for (const n in rig.b) base[n] = prev[n].clone().slerp(base[n], fb);
    base.__pos = prev.__pos.clone().lerp(base.__pos, fb);
  } else L.prev = null;
  // (user: "while she does an action, the idle's own little scenes still play -- the hand to her face") a base that names a
  //  quiet moment holds that moment while an action is on, so only the action and the breathing show
  if (L.act && L.base.m.quiet !== undefined) {
    // (11-05, user: "now and then something is out of place" -- the quiet moment was let go together with the action's
    //  fade-out, so the idle jumped straight back into wherever it had got to: her hand flew up to her face 20 units in a
    //  third of a second. Now she settles into the quiet moment over 0.8 s, holds it until the action is quite gone, and the
    //  idle then goes on from that quiet moment -- see below.)
    //  (counted from when the first action began, so going from one action straight to another doesn't let go of it)
    if (L.base.qStart === undefined) L.base.qStart = now;
    const qw = smooth(Math.min(1, (now - L.base.qStart) / 0.8));
    if (qw > 0.001) { const q = evalInto(rig, L.base.m, L.base.m.quiet);
      for (const n in rig.b) base[n] = base[n].clone().slerp(q[n], qw);
      base.__pos = base.__pos.clone().lerp(q.__pos, qw); }
  }
  let out = base, words = null;
  // the action on top: only on its own joints; it fades in, holds or finishes, fades out
  const a = L.act;
  if (a) {
    const m = a.m, t = now - a.t0;
    const lc = m.kind === 'lib' ? (LIBS[m.lib || 'ual'] || LIBS.ual).clips[m.clip] : null;
    let len = m.kind === 'lib' ? (m.loop ? Infinity : lc.duration) : (m.loop || m.hold ? Infinity : m.len);
    if (m.kind === 'lib' && m.then && t >= lc.duration) {   // (a chain: sit down -> sitting)
      const nx = lib[m.then]; if (nx) { L.act = { m: nx, name: m.then, t0: now, w0: 1, start: now - FADE, ending: false, chained: true }; return update(rig, now, lib); }
    }
    if (!a.ending && t >= len) { a.ending = true; a.endAt = now; }
    let w = a.chained ? 1 : (a.w0 + (1 - a.w0) * smooth((now - a.start) / FADE));
    if (a.ending) {
      if (m.exit && lib[m.exit] && !a.exitPlayed) { a.exitPlayed = true; L.act = { m: lib[m.exit], name: m.exit, t0: now, w0: 1, start: now - FADE, ending: false, chained: true }; return update(rig, now, lib); }
      // (a held pose is first played back to the start -- she gets up -- and only then lets go)
      const endT = m.kind === 'words' && m.hold ? a.endAt + m.len / 1.5 : a.endAt;
      w *= 1 - smooth((now - endT) / FADE);
    }
    a.w = w;
    if (w <= 0.001 && a.ending) { L.act = null; if (L.base.m.quiet !== undefined) { L.base.t0 = now - L.base.m.quiet; L.base.qStart = undefined; } }
    else {
      const tt = m.kind === 'words' && m.hold && a.ending ? Math.max(0, m.len - (now - a.endAt) * 1.5) : t;
      const act = evalInto(rig, m, tt), mk = maskOf(m);
      if (m.kind === 'words') words = wordsAt(m, m.loop ? tt % m.len : Math.min(tt, m.len));
      out = {}; for (const n in rig.b) out[n] = (!mk || mk.has(n)) ? base[n].clone().slerp(act[n], w) : base[n];
      const allBody = !mk || mk.has('AllBody');
      out.__pos = allBody ? base.__pos.clone().lerp(act.__pos, w) : base.__pos;
    }
  }
  if (L.from) {                                    // (from the pose she was in when one action took over from another)
    const f = smooth((now - L.from.at) / FADE);
    if (f >= 1 || now < L.from.at) L.from = null;
    else { const o = {}; for (const n in rig.b) o[n] = L.from.q[n].clone().slerp(out[n], f);
      o.__pos = L.from.pos.clone().lerp(out.__pos, f); out = o; }
  }
  // An authored gesture only borrows its own joints. The seated pose and the
  // reservation beneath it survive the gesture and its fade back to rest.
  if (L.gesture) {
    const { m, start } = L.gesture, t = now - start;
    const weight = smooth(t / FADE) * (1 - smooth((t - m.len) / FADE));
    if (weight > 0) {
      const pose = evalInto(rig, m, t);
      for (const n of wordsMask(m)) if (out[n]) out[n].slerp(pose[n], weight);
    }
  }
  for (const n in rig.b) rig.b[n].quaternion.copy(out[n]);
  rig.b.AllBody.position.copy(out.__pos);
  // (11-05, user: "it's like the upper body and the lower body are two" -- so she can sit and hold hands, sit and arrange
  //  flowers, sit with a book. The hands' layer: a motion with layer: 'up' only moves her hands to where they should go
  //  (手到), and it does so after the rest of her is posed -- standing, walking, sitting, whatever the base and the action
  //  make her -- so the hand reaches from where her shoulder really is. It fades in and out on its own, and goes on
  //  untouched while the action under it changes.)
  let upWords = null; const U = L.up;
  if (U) {
    const m = U.m, t = now - U.t0;
    if (!U.ending && !(m.hold || m.loop) && t >= m.len) { U.ending = true; U.endAt = now; }
    let w = U.w0 + (1 - U.w0) * smooth((now - U.start) / FADE);
    if (U.ending) w *= 1 - smooth((now - U.endAt) / (FADE * 2));
    U.w = w;
    if (w <= 0.001 && U.ending) L.up = null;
    else { upWords = wordsAt(m, m.loop ? t % m.len : Math.min(t, m.len));
      // (and a nod of the head on top of whatever the head is doing -- reading, she looks down at the book)
      // (and turned or tilted -- in a hug, the heads go past each other, one to each side)
      if ((upWords.头点 || upWords.头转 || upWords.头歪) && rig.b.Head)
        rig.b.Head.quaternion.multiply(inFrame(rig, tmpQ.setFromEuler(E.set(-(upWords.头点 || 0) * D * w, (upWords.头转 || 0) * D * w, (upWords.头歪 || 0) * D * w, 'XYZ'))));
      refresh(rig);
      for (const n of ['左', '右']) if (upWords[n + '手到']) reach(rig, n, upWords[n + '手到'], (upWords[n + '手到程度'] ?? 1) * w); }
  }
  // breathing, under everything (YSM study: barely there -- the chest rises a hair, the arms ease out ~1°, every 3 s or so)
  if (rig.breath !== 0) {
    const br = 0.5 - 0.5 * Math.cos(now * 2 * Math.PI / 3.2), k = rig.breath ?? 1;
    const mk = L.act && L.act.w > 0.5 ? maskOf(L.act.m) : null;
    if (rig.b.UpperBody && !(mk && mk.has('UpperBody'))) rig.b.UpperBody.quaternion.multiply(inFrame(rig, tmpQ.setFromEuler(E.set(1.2 * D * br * k, 0, 0, 'XYZ'))));
    for (const n of ['左', '右']) { const A = rig.b[n === '左' ? 'LeftArm' : 'RightArm'];
      if (upWords && upWords[n + '手到']) continue;                 // (an arm the hands' layer holds doesn't breathe out)
      if (A && !(mk && mk.has(A === rig.b.LeftArm ? 'LeftArm' : 'RightArm'))) A.quaternion.multiply(inFrame(rig, tmpQ.setFromEuler(E.set(0, 0, rig.sideX[n] * 1.0 * D * br * k, 'XYZ')))); }
  }
  if (upWords && upWords.表情 && !(words && words.表情)) words = Object.assign({}, words || {}, { 表情: upWords.表情 });
  soften(rig, now);
  refresh(rig);
  if (L.act?.m.deskTyping) {
    const a = L.act, t = a.ending ? Math.max(0, a.m.len - (now - a.endAt) * 1.5) : now - a.t0;
    deskSeatPose(rig, t / a.m.len);
  }
  // stand on the floor: if a sole or a knee went below it, lift her (never pull her down: a jump stays a jump)
  let low = Infinity;
  for (const s of ['Left', 'Right']) {
    const f = rig.b[s + 'Foot'], k = rig.b[s + 'LowerLeg'];
    if (f && rig.sole[s]) for (const p of rig.sole[s]) low = Math.min(low, tv.copy(p).applyMatrix4(rig.restInv[s + 'Foot']).applyMatrix4(f.matrixWorld).y);
    else if (f) low = Math.min(low, f.getWorldPosition(tv).y - rig.footY + 0.1);
    if (k) low = Math.min(low, k.getWorldPosition(tv).y - 1.6);
  }
  // A seated action must solve its legs; floor correction must never lift it off its contact target.
  if (low < 0 && !L.act?.m.deskTyping && !(words?.坐到 && words.坐到程度 > 0)) { rig.b.AllBody.position.add(rig.toParent(new V3(0, -low, 0))); refresh(rig); }
  if (L.act?.m.deskTyping) {
    const a = L.act, t = a.ending ? Math.max(0, a.m.len - (now - a.endAt) * 1.5) : now - a.t0;
    keyboardHands(rig, now, Math.min(1, t / a.m.len));
  }
  if (L.act?.m.seiza) {
    const a = L.act, t = a.ending ? Math.max(0, a.m.len - (now - a.endAt) * 1.5) : now - a.t0;
    seizaPose(rig, t / a.m.len); rig.seizaActive = true;
  } else if (rig.seizaActive) {
    seizaPose(rig, 0);
    rig.seizaActive = false; rig.seizaEnded = true;
  }
  lapDrape(rig);
  return words;                                   // (the words of the playing action: wings, tail, liveliness read them)
}
export function libDuration(clip, lib) { const l = LIBS[lib || 'ual']; return l && l.clips[clip] ? l.clips[clip].duration : 0; }
// (a loop's travel: how far its hips go from start to end; and where its hips are on average once that travel is taken
//  out, measured from the standing reference -- the offset to remove so the body stands where she is)
function loopTravel(clip, c) {
  srcPose(clip, 0, true); const a = swp('DEF-hips'); srcPose(clip, (c.frames - 1.0001) / c.fps, true); c.drift = swp('DEF-hips').sub(a);
  const ref = STAND0.hips || S0['DEF-hips'].p, mid = new V3(), n = 24;
  for (let i = 0; i < n; i++) { const ph = i / n; srcPose(clip, ph * (c.frames - 1) / c.fps, true); mid.add(swp('DEF-hips').sub(ref).sub(c.drift.clone().multiplyScalar(ph))); }
  c.mid = mid.divideScalar(n);
  // (12-19: the walk moved from the motion capture to the library's own (CC0) walk, which walks on the spot: no travel
  //  over the loop. How far it would go is read from its feet instead -- a planted foot slides back by one step while the
  //  body goes on, and a loop is two steps: twice the farthest a foot goes forward and back.)
  if (Math.hypot(c.drift.x, c.drift.z) < 1e-3 * ref.y) {
    const lo = new V3(Infinity, 0, Infinity), hi = new V3(-Infinity, 0, -Infinity);
    for (let i = 0; i < n; i++) { srcPose(clip, i / n * (c.frames - 1) / c.fps, true); const f = swp('DEF-foot.L').sub(swp('DEF-hips'));
      lo.x = Math.min(lo.x, f.x); lo.z = Math.min(lo.z, f.z); hi.x = Math.max(hi.x, f.x); hi.z = Math.max(hi.z, f.z); }
    c.stride = 2 * Math.max(hi.x - lo.x, hi.z - lo.z);
  }
}
export function libSpeed(rig, clip, lib, rate) {          // how fast the library clip walks, in her units per second
  useLib(lib); const c = LIB.clips[clip]; if (!c) return 0;
  if (!c.drift || !c.mid) loopTravel(clip, c);
  return (c.stride ?? Math.hypot(c.drift.x, c.drift.z)) * (rig.hipY / S0['DEF-hips'].p.y) / c.duration * (rate || 1);
}
