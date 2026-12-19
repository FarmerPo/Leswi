// Seiza is a motion, not furniture geometry. Distances come from the body's visible blocks.
import * as THREE from './three/three.module.js';
import { bodyBox, penetration } from './motion.js';
import { visibleMotionParts } from './motion_check_body.js';

const V = THREE.Vector3, Q = THREE.Quaternion, D = Math.PI / 180;
// Half a body voxel also clears the renderer's blended cloth seams, without lifting the knees or hips.
const CLOTH_FLOOR = 0.5;
const smooth = x => { x = Math.max(0, Math.min(1, x)); return x * x * (3 - 2 * x); };
function modelTurn(rig, bone, turn) {
  const inv = rig.person.wrap.getWorldQuaternion(new Q()).invert();
  const parent = inv.clone().multiply(bone.parent.getWorldQuaternion(new Q()));
  bone.quaternion.copy(parent.invert().multiply(turn)); bone.updateWorldMatrix(false, true);
}
function aim(rig, name, childName, direction, weight = 1) {
  const bone = rig.b[name], child = rig.b[childName];
  const rest = child.position.clone().normalize().applyQuaternion(rig.rest[name].mq);
  direction = rest.clone().lerp(direction.normalize(), weight).normalize();
  const target = new Q().setFromUnitVectors(rest, direction);
  modelTurn(rig, bone, target.multiply(rig.rest[name].mq));
}
export function seizaPose(rig, progress, fitting = false) {
  rig.person.motionParts ||= visibleMotionParts(rig.person);
  if (!fitting && !rig.seizaClothPose) { seizaPose(rig, 1, true); }
  const t = Math.max(0, Math.min(1, progress)), W = rig.person.wrap, b = rig.b, R = rig.rest;
  for (const n in b) { b[n].quaternion.copy(R[n].q); b[n].position.copy(R[n].p); }
  for (const p of rig.extraRest) p.bone.quaternion.copy(p.q);
  W.updateMatrixWorld(true);
  const bend = smooth(t), f = rig.facing.z;
  const cloth = rig.seatCloth;
  for (const p of cloth) p.bone.quaternion.copy(p.q);
  if (!rig.seizaTail) {
    rig.seizaTail = [];
    W.traverse(bone => {
      if (/_Tail_\d+$/.test(bone.name)) rig.seizaTail.push({ bone, q: bone.quaternion.clone() });
    });
  }
  for (const p of rig.seizaTail) p.bone.quaternion.copy(p.q);
  const poseLegs = (angle, weight) => {
    for (const L of ['Left', 'Right']) {
      const a = angle * D * weight, c = -100 * D * weight;
      aim(rig, L + 'Leg', L + 'LowerLeg', new V(0, -Math.cos(a), f * Math.sin(a)), weight);
      aim(rig, L + 'LowerLeg', L + 'Foot', new V(0, -Math.cos(c), f * Math.sin(c)), weight);
      modelTurn(rig, b[L + 'Foot'], new Q().setFromAxisAngle(new V(-f, 0, 0), 180 * D * weight).multiply(R[L + 'Foot'].mq));
    }
    W.updateMatrixWorld(true);
  };
  if (rig.seizaThighAngle === undefined) {
    const parts = rig.person.motionParts, hips = parts.filter(p => /pygal/i.test(p.name)), feet = parts.filter(p => p.role === 'foot');
    if (!hips.length || !feet.length) throw Error('身体缺少可测量的臀部或脚跟方块');
    let lo = 35, hi = 80;
    for (let i = 0; i < 16; i++) {
      const angle = (lo + hi) / 2; poseLegs(angle, 1);
      let overlap = 0;
      for (const p of hips) for (const q of feet) {
        const a = bodyBox(p), c = bodyBox(q);
        overlap = Math.max(overlap, penetration(a, c));
      }
      if (overlap <= 1e-7) lo = angle; else hi = angle;
    }
    rig.seizaThighAngle = lo;
  }
  poseLegs(rig.seizaThighAngle, bend);
  const hips = R.LeftLeg.mp.clone().add(R.RightLeg.mp).multiplyScalar(0.5);
  const legParts = rig.seizaLegParts ||= rig.person.motionParts.filter(p => ['leg', 'foot'].includes(p.role));
  const low = (Math.min(...legParts.map(p => bodyBox(p).min.y)) - W.getWorldPosition(new V()).y) / W.getWorldScale(new V()).y;
  const seat = rig.person.chair;
  const target = seat ? W.worldToLocal(seat.localToWorld(seat.userData.sit.clone())) : new V(0, 0.12 / (1.6 / 46.96566), 0);
  const shift = new V((target.x - hips.x) * bend, target.y * bend - low, (target.z - hips.z) * bend);
  b.AllBody.position.copy(R.AllBody.p).add(rig.toParent(shift)); W.updateMatrixWorld(true);
  for (const L of ['Left', 'Right']) {
    const a = 30 * D, c = 65 * D, weight = smooth(t * 4);
    aim(rig, L + 'Arm', L + 'ForeArm', new V((L === 'Left' ? -1 : 1) * 0.35, -Math.cos(a), f * Math.sin(a)), weight);
    aim(rig, L + 'ForeArm', L + 'Hand', new V(0, -Math.cos(c), f * Math.sin(c)), weight);
  }
  W.updateMatrixWorld(true);
  const parts = rig.person.motionParts || [];
  const poseHip = W.worldToLocal(b.LeftLeg.getWorldPosition(new V())).add(W.worldToLocal(b.RightLeg.getWorldPosition(new V()))).multiplyScalar(0.5);
  const solid = fitting ? parts.filter(p => !['skirt', 'accessory'].includes(p.role)).map(bodyBox) : [];
  if (!rig.seizaPanels) {
    const bones = new Set(cloth.map(p => p.bone));
    rig.seizaPanels = cloth.map(panel => ({ ...panel, affected: parts.filter(p => {
      for (let n = p.bone; n; n = n.parent) { if (n === panel.bone) return true; if (bones.has(n)) return false; }
      return false;
    }) }));
    rig.seizaRoots = rig.seizaPanels.filter(p => !bones.has(p.bone.parent)).map(panel => ({ ...panel,
      affected: parts.filter(p => { for (let n = p.bone; n; n = n.parent) if (n === panel.bone) return true; return false; }) }));
  }
  const roots = rig.seizaPanels;
  if (!fitting) {
    for (const panel of roots) {
      const bone = panel.bone;
      bone.quaternion.slerpQuaternions(panel.q, rig.seizaClothPose.get(bone), bend); bone.updateWorldMatrix(false, true);
      const affected = panel.affected;
      const floor = W.getWorldPosition(new V()).y;
      if (affected.some(p => bodyBox(p).min.y < floor + CLOTH_FLOOR)) {
        const center = W.worldToLocal(bone.getWorldPosition(new V()));
        const radial = new V(center.x - poseHip.x, 0, center.z - poseHip.z).normalize();
        const axis = new V(0, -1, 0).cross(radial).normalize();
        const start = W.getWorldQuaternion(new Q()).invert().multiply(bone.getWorldQuaternion(new Q()));
        for (let angle = 0.5; angle <= 30; angle += 0.5) {
          modelTurn(rig, bone, new Q().setFromAxisAngle(axis, angle * D).multiply(start));
          if (affected.every(p => bodyBox(p).min.y >= floor + CLOTH_FLOOR)) break;
        }
      }
    }
  }
  if (fitting) {
    rig.seizaClothPose = new Map();
    for (const panel of roots) {
      const bone = panel.bone, affected = panel.affected;
      const center = W.worldToLocal(bone.getWorldPosition(new V()));
      const radial = new V(center.x - poseHip.x, 0, center.z - poseHip.z).normalize();
      const axis = new V(0, -1, 0).cross(radial).normalize();
      const q0 = W.getWorldQuaternion(new Q()).invert().multiply(bone.getWorldQuaternion(new Q()));
      let chosen = q0.clone(), least = Infinity;
      const scorePose = () => {
        let score = 0;
        for (const part of affected) {
          const box = bodyBox(part), below = Math.max(0, CLOTH_FLOOR - W.worldToLocal(new V(box.c.x, box.min.y, box.c.z)).y);
          score += below * below * 20;
          for (const other of solid) { const d = Math.max(0, penetration(box, other) - 0.8); score += d * d; }
        }
        return score;
      };
      for (let angle = 0; angle <= 110; angle += 5) {
        const q = new Q().setFromAxisAngle(axis, angle * D).multiply(q0);
        modelTurn(rig, bone, q);
        const score = scorePose();
        if (score < least) { least = score; chosen.copy(q); }
        if (score < 1e-10) break;
      }
      modelTurn(rig, bone, chosen);
      for (let pass = 0; pass < 2 && least > 1e-10; pass++) for (const axis of [new V(1, 0, 0), new V(0, 0, 1), new V(0, 1, 0)]) {
        const start = chosen.clone();
        for (const angle of [-20, -10, -5, 5, 10, 20]) {
          const q = new Q().setFromAxisAngle(axis, angle * D).multiply(start);
          modelTurn(rig, bone, q); const score = scorePose();
          if (score < least) { least = score; chosen.copy(q); }
        }
        modelTurn(rig, bone, chosen);
      }
      rig.seizaClothPose.set(bone, bone.quaternion.clone());
    }
  }
  if (!fitting) for (const panel of rig.seizaRoots) {
    const bone = panel.bone, affected = panel.affected;
    const floor = W.getWorldPosition(new V()).y;
    if (affected.every(p => bodyBox(p).min.y >= floor + CLOTH_FLOOR)) continue;
    const center = W.worldToLocal(bone.getWorldPosition(new V())), radial = new V(center.x - poseHip.x, 0, center.z - poseHip.z).normalize();
    const axis = new V(0, -1, 0).cross(radial).normalize(), start = W.getWorldQuaternion(new Q()).invert().multiply(bone.getWorldQuaternion(new Q()));
    for (let angle = 0.5; angle <= 60; angle += 0.5) {
      modelTurn(rig, bone, new Q().setFromAxisAngle(axis, angle * D).multiply(start));
      if (affected.every(p => bodyBox(p).min.y >= floor + CLOTH_FLOOR)) break;
    }
  }
  for (const panel of rig.seizaTail) {
    const bone = panel.bone, next = bone.children.find(n => /_Tail_\d+$/.test(n.name));
    if (!next) continue;
    const child = next.position.clone().normalize();
    const inv = W.getWorldQuaternion(new Q()).invert(), restQ = inv.multiply(bone.getWorldQuaternion(new Q()));
    const u = rig.seizaTail.indexOf(panel) / Math.max(1, rig.seizaTail.length - 1), phi = u * Math.PI * 1.5;
    const direction = child.clone().applyQuaternion(restQ), want = new V(Math.sin(phi), 0.12, -f * Math.cos(phi)).normalize();
    const turn = new Q().setFromUnitVectors(direction, want);
    modelTurn(rig, bone, new Q().slerp(turn, bend).multiply(restQ));
  }
  W.updateMatrixWorld(true);
  return { hip: W.worldToLocal(b.LeftLeg.getWorldPosition(new V())).add(W.worldToLocal(b.RightLeg.getWorldPosition(new V()))).multiplyScalar(0.5).toArray(), low };
}
