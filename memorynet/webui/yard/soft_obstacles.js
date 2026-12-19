// Furniture collision for the existing springs/shader; diagnostics never replace authored poses.
// Only elastic joints rotate;
// attachment positions, segment lengths, cuboid sizes and the rigid skeleton stay fixed.
import * as THREE from './three/three.module.js';
import { visibleMotionParts, isSoftPart } from './motion_check_body.js';
import { furnitureKind, furniturePose, FURNITURE_SPEC, DECOR_SPEC } from './furniture_spec.js';

const V = THREE.Vector3, Q = THREE.Quaternion, M = THREE.Matrix4;
// Physical components need more slots than whole-item envelopes; the shader breaks at uSoftCount.
export const SOFT_GPU_BOXES = 64;
export const SOFT_MAX_STEP_METRES = 0.02, SOFT_MAX_TURN_DEGREES = 2;
export { isSoftPart };
export function softToleranceMetres(part) {
  if (!isSoftPart(part)) return 0.001;
  for (let b = part.bone; b; b = b.parent) if (/tail/i.test(b.name)) return 0.03;
  if (/hair|cheek_lock/i.test(part.bone.name) && !part.bone.children.some(b => /hair|cheek_lock/i.test(b.name))) return 0.03;
  return 0.02;
}
// Framework solids, not occupied-space envelopes: gaps below tops and between legs stay empty.
// Boxes use the contract's metre-valued local frame; rendering styles never supply physics.
function solids(kind, options) {
  const spec = furnitureKind(kind, options), e = spec.envelope;
  const legs = (xs, zs, top, r = 0.025) => xs.flatMap(x => zs.map(z => [x-r, 0, z-r, x+r, top, z+r]));
  switch (kind) {
    case 'desk': return [[e[0], spec.top-0.05, e[2], e[3], spec.top, e[5]], ...legs([-0.55,0.55],[-0.25,0.10],spec.top-0.05)];
    case 'computer': return [spec.keyboard.bounds, [-0.27,0.85,-0.18,0.27,1.21,-0.12], [-0.12,0.74,-0.24,0.12,0.85,-0.07]];
    case 'chair': return [[e[0],spec.top-0.05,e[2],e[3],spec.top,e[5]],
      [e[0],spec.top,0.18,e[3],e[4],e[5]], ...legs([-0.19,0.19],[-0.19,0.19],spec.top-0.05)];
    case 'bed': return [[-1,0.07,-0.60,1,spec.top,0.60], [0.93,0,-0.60,1,e[4],0.60], [-1,0,-0.60,-0.93,0.55,0.60],
      [0.5,spec.top,-0.31,0.9,spec.top+0.11,0.31], ...legs([-0.9,0.9],[-0.5,0.5],0.07,0.035)];
    case 'lamp': return [[-0.225,0,-0.20,0.225,0.55,0.20],[-0.10,0.55,-0.075,-0.05,0.75,-0.025],[-0.20,0.70,-0.18,0.05,0.86,0.10]];
    case 'lowtable': return [[-0.4,0.31,-0.2,0.4,0.34,0.2],...legs([-0.353,0.353],[-0.153,0.153],0.31,0.017)];
    case 'shelf': return [[-0.5,0,-0.15,-0.466,0.8,0.15],[0.466,0,-0.15,0.5,0.8,0.15],[-0.5,0,-0.15,0.5,0.8,-0.12],
      ...[0,0.4,0.766].map(y=>[-0.466,y,-0.12,0.466,y+0.034,0.15])];
    case 'plant': return [[-0.15,0,-0.15,0.15,0.30,0.15],[-0.017,0.30,-0.017,0.017,1.10,0.017],[-0.24,0.55,-0.16,0.20,1.27,0.20]];
    default: return [e];
  }
}
function solidBox(a, matrix, m, id, kind, index) {
  const c = new V(...a.slice(0,3)).add(new V(...a.slice(3))).multiplyScalar(0.5/m).applyMatrix4(matrix);
  const q = { name: id, part: kind+'-'+index, kind, floorBound: a[1]<=0.001,
    seat: ['chair','bed','cushion'].includes(kind) && index === 0,
    c, axes: [new V(1,0,0),new V(0,1,0),new V(0,0,1)].map(v=>v.transformDirection(matrix)),
    half: [0,1,2].map(i=>(a[i+3]-a[i])/(2*m)), min: new V(), max: new V() };
  q.rotation = new Q().setFromRotationMatrix(new M().makeBasis(...q.axes));
  for (const k of ['x','y','z']) {
    const r=q.axes.reduce((sum,v,i)=>sum+Math.abs(v[k])*q.half[i],0); q.min[k]=c[k]-r; q.max[k]=c[k]+r;
  }
  return q;
}
// Live recipes are baked about rect's centre; placement retains the canonical origin/yaw.
export function softFurnitureBoxes(items, m) {
  return items.flatMap(p => {
    let kind = p.kind || p.placement?.kind || p.shape?.kind;
    if (['rug','scroll','curtain','step'].includes(kind) || !kind) return [];
    if (['pocket','slider'].includes(kind)) kind='door';
    if (!Object.hasOwn(FURNITURE_SPEC,kind) && !Object.hasOwn(DECOR_SPEC,kind)) return [];
    const matrix = new M();
    if (p.at) {
      const at=furniturePose(p.at); matrix.makeRotationY(at.rotation).setPosition(at.x/m,at.y/m,at.z/m);
    } else if (p.object) {
      p.object.updateWorldMatrix(true,false);
      const origin=p.placement?.origin, rect=p.rect;
      const offset=origin ? new V(origin[0]-(rect[0]+rect[2])/2,origin[1]-p.base,origin[2]-(rect[1]+rect[3])/2) : new V();
      const direction=p.shape?.facing || p.shape?.head;
      const compass=kind==='bed' ? {east:0,north:Math.PI/2,west:Math.PI,south:-Math.PI/2} : {north:0,east:-Math.PI/2,south:Math.PI,west:Math.PI/2};
      const yaw=p.placement?.rotation ?? (compass[direction] || 0);
      matrix.copy(p.object.matrixWorld).multiply(new M().makeTranslation(...offset.toArray())).multiply(new M().makeRotationY(yaw));
    } else return [];
    const options={variant:p.shape?.kind==='slider' ? 'slider' : undefined};
    const build=(k,id)=>solids(k,options).map((box,i)=>solidBox(box,matrix,m,id,k,i));
    const out=build(kind,p.id);
    if (kind==='desk' && p.desk) out.push(...build('computer',p.id+'-computer'));
    return out;
  });
}
export function nearbyFurniture(person, boxes, m) {
  const p = person.wrap.position, margin = 0.5 / m, r = 2 / m;
  let cached = person.furnitureNeighborhood;
  // Only rescan the whole layout after moving half a metre. The margin belongs
  // to the CPU candidates, never to the GPU's limited collider slots.
  if (cached?.boxes !== boxes || cached.m !== m || Math.hypot(cached.x - p.x, cached.z - p.z) > margin) {
    const reach = r + margin;
    const candidates = boxes.filter(b => p.x >= b.min.x - reach && p.x <= b.max.x + reach &&
      p.z >= b.min.z - reach && p.z <= b.max.z + reach);
    cached = person.furnitureNeighborhood = { boxes, x: p.x, z: p.z, m, candidates };
  }
  if (cached.px !== p.x || cached.pz !== p.z) {
    cached.near = cached.candidates.filter(b => p.x >= b.min.x - r && p.x <= b.max.x + r &&
      p.z >= b.min.z - r && p.z <= b.max.z + r);
    cached.px = p.x; cached.pz = p.z;
  }
  return cached.near;
}
const contactLocal = new V(), contactOut = new V();
function localPoint(box, point, out) {
  out.copy(point).sub(box.c || contactOut.set(0,0,0));
  if (box.axes) out.set(out.dot(box.axes[0]),out.dot(box.axes[1]),out.dot(box.axes[2]));
  return out;
}
function bounds(box, axis, high) {
  return box.half ? (high ? 1 : -1)*box.half[axis] : (high ? box.max : box.min).getComponent(axis);
}
export function furnitureContains(box, point) {
  if (point.x<=box.min.x || point.x>=box.max.x || point.y<=box.min.y || point.y>=box.max.y || point.z<=box.min.z || point.z>=box.max.z) return false;
  const p=localPoint(box,point,contactLocal);
  for (let i=0;i<3;i++) if (p.getComponent(i)<=bounds(box,i,false) || p.getComponent(i)>=bounds(box,i,true)) return false;
  return true;
}
// Re-evaluate at the actual endpoint every step; never pin all contacts to the first approach side.
export function furnitureDirection(person, box, point) {
  const p=localPoint(box,point,contactLocal);
  person.softSides ||= new Map();
  const out=person.softSides.get(box) || new V();
  let depth=Infinity, axis=1, sign=1;
  for (let i=0;i<3;i++) for (const s of [-1,1]) {
    if (i===1 && s<0 && (box.floorBound ?? box.min.y<=0.001)) continue;
    const d=s>0 ? bounds(box,i,true)-p.getComponent(i) : p.getComponent(i)-bounds(box,i,false);
    if (d<depth) {depth=d;axis=i;sign=s;}
  }
  // Contact with a seat's upper half supports cloth; the underside remains an underside.
  if (box.seat && (person.clothFree || person.words?.坐到程度)>0.05 && p.y>=0) {axis=1;sign=1;}
  if (box.axes) out.copy(box.axes[axis]).multiplyScalar(sign); else out.set(0,0,0).setComponent(axis,sign);
  person.softSides.set(box,out); return out;
}
function contactDepth(box, point, direction) {
  const p=localPoint(box,point,contactLocal);
  let depth=0;
  for (let i=0;i<3;i++) {
    const d=box.axes ? direction.dot(box.axes[i]) : direction.getComponent(i);
    if (Math.abs(d)>0.5) depth=(d>0 ? bounds(box,i,true)-p.getComponent(i) : p.getComponent(i)-bounds(box,i,false));
  }
  return depth;
}
const springTarget = new V(), springFrom = new V(), springTo = new V(), springBefore = new V(), springDelta = new V(), springUnit = new V();
const springTurn = new Q(), springIdentity = new Q();
// Called inside the original Verlet collision loop, not as another body pass.
export function springFurniture(person, joint, next, head, m, seconds, displayFrame) {
  const boxes = person.furnitureBoxes;
  if (!boxes?.length) return;
  let target;
  if (person.furniturePushFrame !== displayFrame) { person.furniturePushFrame = displayFrame; person.furniturePushStep = 0; person.furniturePushTurn = 0; }
  for (const box of boxes) {
    const point = target || next;
    if (!furnitureContains(box, point)) continue;
    target ||= springTarget.copy(next);
    const dir = furnitureDirection(person, box, target);
    const depth = contactDepth(box, target, dir);
    target.addScaledVector(dir, depth + 0.001 / m);
  }
  if (!target) return;
  if (!joint.furnitureGroup) {
    joint.furnitureGroup = joint; joint.furnitureReach = joint.len;
    for (let b = joint.b?.parent; b; b = b.parent) {
      const ancestor = person.joints?.find(j => j.b === b);
      if (ancestor) joint.furnitureGroup = ancestor;
    }
  }
  const group = joint.furnitureGroup;
  if (group.furnitureFrame !== displayFrame) { group.furnitureFrame = displayFrame; group.furnitureUsed = 0; }
  const budget = Math.max(0, Math.min(1, seconds * 60, 1 - (group.furnitureUsed || 0)));
  if (!budget) return;
  const from = springFrom.copy(next).sub(head);
  const to = springTo.copy(target).sub(head), angle = from.angleTo(to);
  if (angle < 1e-8) return;
  const limit = Math.min(SOFT_MAX_TURN_DEGREES * Math.PI / 180, SOFT_MAX_STEP_METRES / (m * joint.furnitureReach)) * budget;
  const used = Math.min(angle, limit), q = springTurn.setFromUnitVectors(springUnit.copy(from).normalize(), to.normalize());
  q.slerp(springIdentity, 1 - used / angle);
  const before = springBefore.copy(next); next.copy(head).add(from.applyQuaternion(q));
  joint.prev.add(springDelta.copy(next).sub(before)); // Move both endpoints: no rebound velocity.
  group.furnitureUsed = (group.furnitureUsed || 0) + used / (limit / budget);
  person.furniturePushStep = Math.max(person.furniturePushStep || 0, group.furnitureUsed * SOFT_MAX_STEP_METRES);
  person.furniturePushTurn = Math.max(person.furniturePushTurn || 0, group.furnitureUsed * SOFT_MAX_TURN_DEGREES);
  return true;
}
function stateOf(person) {
  const parts = person.motionParts ||= visibleMotionParts(person);
  if (person.softObstacles?.parts === parts) return person.softObstacles;
  const soft = parts.filter(isSoftPart), nodes = [], boneSet = new Set();
  for (const p of soft) boneSet.add(p.bone);
  const under = (p, bone) => { for (let b = p.bone; b; b = b.parent) if (b === bone) return true; return false; };
  person.wrap.traverse(bone => {
    if (!boneSet.has(bone) || !/hair|tail|cheek_lock/i.test(bone.name) || parts.some(p => !isSoftPart(p) && under(p, bone))) return;
    // Cache one conservative local union per posed bone; the checker keeps every cuboid.
    const local = new THREE.Box3();
    for (const p of soft.filter(p => p.bone === bone)) for (const x of [-1, 1]) for (const y of [-1, 1]) for (const z of [-1, 1])
      local.expandByPoint(new V(x * p.size.x / 2, y * p.size.y / 2, z * p.size.z / 2).applyMatrix4(p.matrix));
    const proxy = { bone, matrix: new M().makeTranslation(...local.getCenter(new V()).toArray()), size: local.getSize(new V()) };
    const corners = [];
    for (const x of [-1, 1]) for (const y of [-1, 1]) for (const z of [-1, 1])
      corners.push(new V(x * proxy.size.x / 2, y * proxy.size.y / 2, z * proxy.size.z / 2).applyMatrix4(proxy.matrix));
    nodes.push({ bone, corners });
  });
  // Cache descendant reach before animation starts, never on the first contact.
  const jointByBone = new Map([...(person.joints || []), ...(person.tail || [])].map(j => [j.b, j]));
  for (const j of jointByBone.values()) {
    j.furnitureReach = j.len; j.furnitureGroup = j;
    for (let b = j.b.parent; b; b = b.parent) if (jointByBone.has(b)) j.furnitureGroup = jointByBone.get(b);
  }
  for (const part of soft) {
    let reach = part.size.length() / 2 + new V().setFromMatrixPosition(part.matrix).length();
    for (let b = part.bone; b; b = b.parent) {
      const j = jointByBone.get(b);
      if (j) j.furnitureReach = Math.max(j.furnitureReach, reach);
      reach += b.position.length();
    }
  }
  return person.softObstacles = { parts, nodes };
}
export function prepareSoftFurniture(person) { stateOf(person); }
// Diagnostics observe the authored animation and the original springs; never pose hair/tails.
export function measureSoftParts(person, { metersPerUnit: m, displayFrame } = {}) {
  const began = performance.now(), state = stateOf(person);
  const measure = !person.mesh || person.measureSoftMotion;
  let step = null, turn = null;
  if (measure) {
    person.wrap.updateMatrixWorld(true);
    step = 0; turn = 0;
    for (const n of state.nodes) {
      n.points ||= n.corners.map(() => new V());
      n.rotation ||= new Q(); n.matrix ||= new M();
      n.current ||= new V(); n.currentRotation ||= new Q();
      for (let i = 0; i < n.corners.length; i++) {
        n.current.copy(n.corners[i]).applyMatrix4(n.bone.matrixWorld);
        if (state.measured) step = Math.max(step, n.current.distanceTo(n.points[i]) * m);
        n.points[i].copy(n.current);
      }
      n.currentRotation.setFromRotationMatrix(n.matrix.extractRotation(n.bone.matrixWorld));
      if (state.measured) turn = Math.max(turn, n.currentRotation.angleTo(n.rotation) * 180 / Math.PI);
      n.rotation.copy(n.currentRotation);
    }
    state.measured = true;
  }
  return { nearby: person.furnitureBoxes || [], maxTurnDegrees: turn, maxStepMetres: step,
    pushStepMetres: person.furniturePushFrame === displayFrame ? person.furniturePushStep || 0 : 0,
    pushTurnDegrees: person.furniturePushFrame === displayFrame ? person.furniturePushTurn || 0 : 0, ms: performance.now() - began };
}

// World-space post-skinning cloth constraint. Keep it after body/seat pushes so
// those passes cannot put a corner back into furniture or below the floor.
export const SOFT_GPU_DECLARATIONS = `uniform mat4 uSoftWorld; uniform mat4 uSoftLocal;
uniform vec3 uSoftMin[${SOFT_GPU_BOXES}]; uniform vec3 uSoftMax[${SOFT_GPU_BOXES}]; uniform vec3 uSoftDir[${SOFT_GPU_BOXES}];
uniform vec4 uSoftRotation[${SOFT_GPU_BOXES}]; uniform vec3 uSoftCenter[${SOFT_GPU_BOXES}];
uniform int uSoftCount; uniform float uSoftFloor; uniform float uSoftPushLimit;
vec3 softRotate(vec4 q, vec3 p) { return p + 2.0 * cross(q.xyz, cross(q.xyz, p) + q.w*p); }`;
export const SOFT_GPU_PUSH = `
vec3 softP = (uSoftWorld * vec4(transformed, 1.0)).xyz;
vec3 softStart = softP;
{
  softP.y = max(softP.y, uSoftFloor);
  for (int k = 0; k < ${SOFT_GPU_BOXES}; k++) {
    if (k >= uSoftCount) break;
    vec3 mn = uSoftMin[k], mx = uSoftMax[k];
    vec3 offset = softP-uSoftCenter[k];
    // A conservative sphere rejects distant components before quaternion work.
    if (dot(offset,offset)>dot(mx,mx)) continue;
    vec4 rot = uSoftRotation[k], invRot = vec4(-rot.xyz,rot.w);
    vec3 localP = softRotate(invRot,offset);
    if (all(greaterThan(localP, mn)) && all(lessThan(localP, mx))) {
      vec3 lo = localP - mn, hi = mx - localP;
      vec3 dir = softRotate(invRot,uSoftDir[k]);
      if (dir.y < -0.5 && uSoftCenter[k].y+mn.y<=uSoftFloor+0.001) dir=vec3(0.0,1.0,0.0);
      float best = dot(hi, max(dir, vec3(0.0))) + dot(lo, max(-dir, vec3(0.0)));
      // Choose the current vertex's face, not the character origin's cached side.
      if (lo.x < best) { best=lo.x;dir=vec3(-1.0,0.0,0.0); }
      if (hi.x < best) { best=hi.x;dir=vec3(1.0,0.0,0.0); }
      if (hi.y < best) { best=hi.y;dir=vec3(0.0,1.0,0.0); }
      if (lo.z < best) { best=lo.z;dir=vec3(0.0,0.0,-1.0); }
      if (hi.z < best) { best=hi.z;dir=vec3(0.0,0.0,1.0); }
      if (uSoftCenter[k].y+mn.y>uSoftFloor+0.001 && lo.y<best) { best=lo.y;dir=vec3(0.0,-1.0,0.0); }
      float edge = min(min(min(lo.x, lo.y), min(lo.z, hi.x)), min(hi.y, hi.z));
      softP += softRotate(rot,dir) * min(best + 0.001, uSoftPushLimit) * smoothstep(0.0, uSoftPushLimit * 2.0, edge);
    }
  }
}
softP.y = max(softP.y, uSoftFloor);
vec3 softDelta = softP - softStart;
softP = softStart + softDelta * min(1.0, uSoftPushLimit / max(length(softDelta), 0.000001));
transformed = (uSoftLocal * vec4(softP, 1.0)).xyz;`;
