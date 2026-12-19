// Standalone collision geometry; no renderer, home, textures, or user data.
import * as THREE from './three/three.module.js';
import { makeRig } from './motion.js';

const D = Math.PI / 180;
const ROLES = new Set(['hand', 'arm', 'body', 'face', 'skirt', 'leg', 'foot', 'accessory', 'ignore']);
// The existing display's hidden legacy groups, shared across bodies, not member identities.
const hidden = n => /_armor|underwear/i.test(n) ||
  ['weapon', 'attack_tx', 'RightForeArm_xz', 'LeftForeArm_xz', 'right_xz2', 'left_xz2',
    'wing', 'ztxx', 'beijing', 'dengji', 'wb', 'left_ear', 'right_ear', 'fashi'].includes(n);
function roleOf(b, overrides) {
  // Semantic branches win over a nearer generic limb/root name, including hanging hair locks.
  for (let p = b; p; p = p.parent) if (Object.hasOwn(overrides, p.name)) return overrides[p.name];
  for (let p = b; p; p = p.parent)
    if (/hair|tail|wing|horn|(?:^|_)ear(?:_|ring|$)|ahoge|cheek_lock|fluke|headdress|black_rose|head_beads|flower_ribbon|_chain_|头发|尾巴|翅膀/i.test(p.name)) return 'accessory';
  for (let p = b; p; p = p.parent) {
    if (/skirt|robe|train|(?:^|_)tabs?(?:_|$)|裙/i.test(p.name)) return 'skirt';
    if (/cape/i.test(p.name)) return 'body';
    if (/^(Left|Right)Hand$/.test(p.name)) return 'hand';
    if (/^(Left|Right)(Arm|ForeArm)$/.test(p.name)) return 'arm';
    if (/^(Left|Right)Foot$/.test(p.name)) return 'foot';
    if (/^(Left|Right)(Leg|LowerLeg)$/.test(p.name)) return 'leg';
    if (/^(Head|AllHead)$/.test(p.name)) return 'face';
    if (/^(UpperBody|UpBody|DownBody)$/.test(p.name)) return 'body';
  }
  return null;
}
function blockPart(bone, e, role) {
  const o = bone.userData.origin, center = new THREE.Vector3(...e.from).add(new THREE.Vector3(...e.to)).multiplyScalar(0.5);
  const origin = new THREE.Vector3(...(e.origin || o));
  const matrix = new THREE.Matrix4().makeTranslation(...origin.clone().sub(new THREE.Vector3(...o)).toArray())
    .multiply(new THREE.Matrix4().makeRotationFromEuler(new THREE.Euler(...(e.rotation || [0, 0, 0]).map(v => v * D), 'ZYX')))
    .multiply(new THREE.Matrix4().makeTranslation(...center.sub(origin).toArray()));
  const size = new THREE.Vector3(...e.to).sub(new THREE.Vector3(...e.from));
  size.set(Math.abs(size.x), Math.abs(size.y), Math.abs(size.z)).max(new THREE.Vector3(0.001, 0.001, 0.001));
  return { bone, matrix, size, role, name: bone.name + '/' + e.name };
}
// Hair, tails, wings and cloth spring on their own; other accessories are carried stiffly by their bones.
const elasticName = /hair|tail|wing|skirt|robe|cape|train|(?:^|_)tabs?(?:_|$)|cheek_lock/i;
export function isSoftPart(part) {
  if (!['accessory', 'skirt'].includes(part.role)) return false;
  for (let b = part.bone; b; b = b.parent) if (elasticName.test(b.name)) return true;
  return false;
}
// The live renderer and the isolated checker use the identical visible cuboids.
export function visibleMotionParts(person) {
  const parts = [];
  person.wrap.traverse(bone => {
    for (const e of bone.userData.own || []) {
      if (e.visibility === false || (e.faces && !Object.values(e.faces).some(f => f.texture != null))) continue;
      const role = roleOf(bone, {});
      if (role === 'ignore') continue;
      const part = blockPart(bone, e, role || 'unknown');
      // Animated eyelids/mouths/blush use nonuniform scales; enclose every rendered corner conservatively.
      if (role === 'face') part.conservativeShearBounds = true;
      parts.push(part);
    }
  });
  return parts;
}
export function blockBody(data, id, overrides = {}) {
  const wrap = new THREE.Group(), byName = {}, parts = [], unknown = [];
  const groups = new Map(data.groups.map(g => [g.uuid, g]));
  const elements = new Map(data.elements.map(e => [e.uuid, e]));
  function build(node, parent, po, invisible = false) {
    const g = groups.get(node.uuid);
    if (!g) throw Error('身体缺少关节资料');
    if (hidden(g.name)) return;
    const o = g.origin || [0, 0, 0], b = new THREE.Bone(); b.name = g.name;
    b.position.fromArray(o).sub(new THREE.Vector3(...po));
    b.rotation.set(...(g.rotation || [0, 0, 0]).map(v => v * D), 'ZYX');
    parent.add(b); byName[b.name] ||= b;
    const hide = invisible || g.visibility === false;
    b.userData.own = []; b.userData.origin = o;
    for (const c of node.children) {
      if (typeof c !== 'string') { build(c, b, o, hide); continue; }
      const e = elements.get(c);
      if (!e || hide || e.visibility === false) continue;
      if ((e.type || 'cube') !== 'cube') throw Error('身体含非方块几何，请提供按实际形状分解的碰撞体');
      if (e.faces && !Object.values(e.faces).some(f => f.texture != null)) continue;
      b.userData.own.push(e);
      const role = roleOf(b, overrides);
      if (!role) { unknown.push(b.name + '/' + e.name); continue; }
      if (!ROLES.has(role)) throw Error('身体部位分类无效');
      if (role === 'ignore') continue;
      parts.push(blockPart(b, e, role));
    }
  }
  for (const n of data.outliner) {
    if (typeof n === 'string') unknown.push(n);
    else build(n, wrap, [0, 0, 0]);
  }
  // Elements in removed legacy branches are deliberately not part of the displayed body.
  wrap.updateMatrixWorld(true);
  const person = { wrap, byName };
  return collisionBody(person, parts, id, unknown);
}

// Importers supply boxes fitted to their own geometry, with semantic roles and bone-local matrices.
// No joint-distance guesses can certify a new body. Non-box/soft geometry must be supplied by its importer.
export function collisionBody(person, parts, id, unknown = []) {
  const needed = ['AllBody', 'UpBody', 'UpperBody', 'Head', 'LeftArm', 'RightArm', 'LeftForeArm',
    'RightForeArm', 'LeftHand', 'RightHand', 'LeftLeg', 'RightLeg', 'LeftLowerLeg', 'RightLowerLeg', 'LeftFoot', 'RightFoot'];
  if (!id || needed.some(n => !person.byName[n])) throw Error('身体缺少标识或动作关节映射');
  if (parts.some(p => !ROLES.has(p.role) || !p.bone || !p.matrix?.isMatrix4 || !p.size?.isVector3 ||
      !p.size.toArray().every(v => Number.isFinite(v) && v > 0) || !p.matrix.elements.every(Number.isFinite)))
    throw Error('碰撞体缺少有效的形状、部位或关节');
  const rig = makeRig(person);
  person.motionParts = parts;
  if (!Number.isFinite(rig.hipY) || rig.hipY <= 0 || parts.some(p =>
      !p.bone.matrixWorld.elements.every(Number.isFinite) || Math.abs(p.bone.matrixWorld.determinant()) < 1e-12))
    throw Error('身体变换或尺寸无效');
  const rest = [];
  person.wrap.updateMatrixWorld(true);
  const restWorld = new Map();
  person.wrap.traverse(b => { rest.push({ b, q: b.quaternion.clone(), p: b.position.clone() }); restWorld.set(b, b.matrixWorld.clone()); });
  return { id, person, parts, rig, rest, restWorld, unknown, scale: rig.hipY,
    reset() {
      for (const r of rest) { r.b.quaternion.copy(r.q); r.b.position.copy(r.p); }
      rig.layers = { base: null, prev: null, act: null }; rig.soft = {}; delete rig._lastNow;
      person.wrap.updateMatrixWorld(true);
    } };
}
