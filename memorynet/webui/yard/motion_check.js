// Discrete rehearsal using the existing player and each body's own oriented blocks.
import * as THREE from './three/three.module.js';
import { play, update, stop, stopUp, WORDS, bodyBox as box, penetration, overlap } from './motion.js';
import { isSoftPart } from './motion_check_body.js';

const V = THREE.Vector3, M = THREE.Matrix4;
const LABEL = { hand: '手', arm: '胳膊', body: '身体', face: '头脸', skirt: '裙子', leg: '腿', foot: '脚', ground: '地面', trinket: '硬饰物' };
const CONTACT = 1;
export { box as bodyBox, penetration };
export function partLabel(name, role) {
  const side = /Left/.test(name) ? '左' : /Right/.test(name) ? '右' : '';
  const limb = role === 'arm' ? (/ForeArm/.test(name) ? '前臂' : /^(Left|Right)Arm\//.test(name) ? '上臂' : '胳膊') : LABEL[role];
  return side + limb + '（' + name + '）';
}
const proof = new WeakMap();
const clone = x => JSON.parse(JSON.stringify(x));
// (11-17) a stiff accessory (a waist chain) cutting into her own leg is a hit too; hair and cloth keep their springs
const PAIRS = [['hand', 'body'], ['hand', 'face'], ['hand', 'skirt'], ['arm', 'body'],
  ['arm', 'face'], ['arm', 'skirt'], ['leg', 'skirt'], ['trinket', 'leg'], ['foot', 'ground']];
export const COVERAGE = PAIRS.map(p => p.map(k => LABEL[k]).join('—'));

function jointCuts(body) {
  if (body._jointCuts?.parts === body.parts) return body._jointCuts;
  const cuts = new Map(), exemptions = [], joints = new Set(Object.values(body.rig.b));
  const jointOf = bone => { for (let p = bone; p; p = p.parent) if (joints.has(p)) return p; };
  const parentJoint = bone => { for (let p = bone.parent; p; p = p.parent) if (joints.has(p)) return p; };
  // Only a directly articulated arm/body pair may lose its bind-pose connection region.
  // Keep the distal box: a later pose folding the upper arm into the torso must still fail.
  for (const p of body.parts.filter(p => p.role === 'arm' && jointOf(p.bone))) {
    const joint = jointOf(p.bone), parent = parentJoint(joint), child = [...joints].find(b => parentJoint(b) === joint);
    if (!parent || !child) continue;
    const restBox = part => box({ ...part, bone: { matrixWorld: body.restWorld.get(part.bone) }, _box: null });
    const x = restBox(p), direction = new V().setFromMatrixPosition(body.restWorld.get(child))
      .sub(new V().setFromMatrixPosition(body.restWorld.get(joint))).normalize();
    if (!direction.lengthSq()) continue;
    const alignment = x.axes.map(a => Math.abs(a.dot(direction))), axis = alignment.indexOf(Math.max(...alignment));
    const sign = Math.sign(x.axes[axis].dot(direction)), unit = x.half[axis] * 2 / p.size.getComponent(axis);
    for (const q of body.parts.filter(q => q.role === 'body' && jointOf(q.bone) === parent)) {
      const y = restBox(q);
      if (penetration(x, y) <= body.scale * 0.0001) continue;
      const edge = y.c.clone().sub(x.c).dot(x.axes[axis]) + sign *
        (y.axes.reduce((sum, a, i) => sum + y.half[i] * Math.abs(a.dot(x.axes[axis])), 0) + body.scale * 0.0001);
      const lo = sign > 0 ? Math.min(x.half[axis], Math.max(-x.half[axis], edge)) : -x.half[axis];
      const hi = sign < 0 ? Math.max(-x.half[axis], Math.min(x.half[axis], edge)) : x.half[axis];
      const size = p.size.clone().setComponent(axis, (hi - lo) / unit);
      const offset = new V().setComponent(axis, (hi + lo) / (2 * unit));
      const trimmed = hi > lo ? { ...p, size, matrix: p.matrix.clone().multiply(new M().makeTranslation(...offset.toArray())), _box: null } : null;
      if (!cuts.has(p)) cuts.set(p, new Map());
      cuts.get(p).set(q, trimmed);
      exemptions.push({ part: p.name, against: q.name, partLabel: partLabel(p.name, p.role), againstLabel: partLabel(q.name, q.role),
        joint: joint.name, a: p.role, b: q.role,
        excludedLength: x.half[axis] * 2 - (hi - lo), remainingLength: hi - lo,
        reason: '仅豁免静止姿态的关节连接段；远端仍检查' });
    }
  }
  return body._jointCuts = { parts: body.parts, cuts, exemptions };
}
export function inspectFrame(body, contact = CONTACT) {
  body.person.wrap.updateMatrixWorld(true);
  const { cuts } = jointCuts(body);
  const groups = {}, bounds = {}, hits = [];
  for (const p of body.parts) (groups[p.role === 'accessory' && !isSoftPart(p) ? 'trinket' : p.role] ||= []).push(box(p));
  for (const [role, boxes] of Object.entries(groups)) {
    const bb = new THREE.Box3(); for (const q of boxes) { bb.expandByPoint(q.min); bb.expandByPoint(q.max); } bounds[role] = bb;
  }
  for (const [a, b] of PAIRS) {
    if (b !== 'ground' && (!bounds[a] || !bounds[b] || !overlap(bounds[a], bounds[b]))) continue;
    for (const x of groups[a] || []) {
      if (b === 'ground') {
        if (x.min.y < -contact) hits.push({ part: x.name, against: '地面', a, b, depth: -x.min.y, excess: -x.min.y - contact });
        continue;
      }
      if (!overlap(x, bounds[b])) continue;
      for (const y of groups[b] || []) {
        const pair = cuts.get(x.source), trimmed = pair?.get(y.source);
        if (pair?.has(y.source) && !trimmed) continue;
        const d = penetration(trimmed ? box(trimmed) : x, y);
        if (d > contact) hits.push({ part: x.name, against: y.name, a, b, depth: d, excess: d - contact });
      }
    }
  }
  return hits.map(h => ({ ...h, partLabel: partLabel(h.part, h.a), againstLabel: partLabel(h.against, h.b) }));
}
function validate(m) {
  if (!m || (m.kind && m.kind !== 'words') || !Number.isFinite(m.len) || m.len <= 0 || m.len > 30 ||
      !Array.isArray(m.keys) || !m.keys.length || m.keys.length > 128) throw Error('请提供 0～30 秒、1～128 个关键时刻的关节动作');
  if (m.layer !== undefined && !['base', 'up'].includes(m.layer)) throw Error('动作层无效');
  if (['hold', 'loop', 'chair', 'lie', 'skirtFree', 'deskTyping', 'seiza'].some(k => m[k] !== undefined && typeof m[k] !== 'boolean')) throw Error('动作选项必须是真或假');
  let last = -1;
  for (const k of m.keys) {
    if (!Number.isFinite(k.t) || k.t < 0 || k.t > m.len || k.t <= last) throw Error('关键时刻必须递增且在动作时长内');
    last = k.t;
    for (const [ch, v] of Object.entries(k)) {
      if (ch === 't') continue;
      if (!WORDS.includes(ch) || (typeof v !== 'string' && !Number.isFinite(v))) throw Error('关节词或数值无效：' + ch);
      if (typeof v === 'string' && ch !== '坐到' && ch !== '表情' && !/手到$/.test(ch)) throw Error('角度和位置必须是数值：' + ch);
      if (typeof v !== 'string' && (ch === '坐到' || ch === '表情' || /手到$/.test(ch))) throw Error('目标必须是文字：' + ch);
      if (typeof v === 'number' && Math.abs(v) > 720) throw Error('关节数值超出检查范围：' + ch);
    }
  }
}
function missingContext(body, m) {
  const problems = [];
  if (m.deskTyping && !body.person.deskHands) problems.push('缺少桌子的双手目标，不能核验打字接触');
  const ownTargets = ['下巴', '嘴边', '左脸', '右脸', '头顶', '胸前', '合掌', '左腰', '右腰', '身前', '左膝', '右膝', '地面'];
  for (const k of m.keys) for (const [ch, v] of Object.entries(k)) {
    if (ch === '坐到' && !body.person.chair) problems.push('缺少座面，不能核验坐到目标');
    if (/手到$/.test(ch) && !ownTargets.includes(v)) {
      const p = body.person, available = v === '对方' ? p.pairSpot : v === '物件' ? p.handleSpot :
        ['书左', '书右'].includes(v) ? p.book?.userData.spot : null;
      if (typeof available !== 'function') problems.push('缺少手部目标「' + v + '」，不能核验接触动作');
    }
  }
  return [...new Set(problems)];
}
function rehearse(body, motion, fps) {
  body.reset();
  const m = clone(motion); m.kind ||= 'words';
  const lib = { 安静站立: { kind: 'words', layer: 'base', len: 1, loop: true, keys: [{ t: 0 }] }, 试演: m };
  play(body.rig, '安静站立', lib, 0); play(body.rig, '试演', lib, 0);
  const end = m.len + (m.hold ? 0.5 : 0.35), duration = end + (m.hold ? m.len / 1.5 + 0.65 : 0);
  // Include exact authored key times as well as fixed-rate frames and the endpoint.
  const times = new Set([0, end, duration, m.len, ...m.keys.map(k => k.t)]);
  for (let f = 0; f <= Math.ceil(duration * fps); f++) times.add(Math.min(duration, f / fps));
  const samples = [...times].sort((a, b) => a - b), failures = [], summary = new Map();
  let stopped = false, worst = 0;
  for (let frame = 0; frame < samples.length; frame++) {
    const t = samples[frame];
    if (m.hold && !stopped && t >= end) { (m.layer === 'up' ? stopUp : stop)(body.rig, end); stopped = true; }
    update(body.rig, t, lib);
    for (const h of inspectFrame(body)) {
      worst = Math.max(worst, h.excess);
      const key = JSON.stringify([h.part, h.against]), entry = summary.get(key);
      if (!entry) { const issue = { ...h, frame, seconds: t, firstFrame: frame, firstSeconds: t, lastFrame: frame, count: 1 }; summary.set(key, issue); failures.push(issue); }
      else { if (entry.lastFrame !== frame) entry.count++; entry.lastFrame = frame;
        if (h.depth > entry.depth) { Object.assign(entry, h); entry.frame = frame; entry.seconds = t; } }
    }
  }
  return { frames: samples.length, duration, fps, issues: failures, worst };
}
function candidates(m, body, run, adjustable) {
  if (run.worst > body.scale * 0.015) return [];
  const out = [];
  const contact = m.keys.some(k => Object.keys(k).some(ch => /手到$/.test(ch))) || m.chair || m.lie || m.skirtFree;
  if (contact) return out;
  // A tiny floor lift is safe only for upright motions with no explicit seat/contact target.
  if (run.issues.length && run.issues.every(i => i.b === 'ground') &&
      m.keys.every(k => Math.abs(k.全身前后 || 0) < 20 && Math.abs(k.全身侧翻 || 0) < 20)) {
    const delta = run.worst / body.scale + 0.0002;
    if (delta <= 0.01) { const c = clone(m); c.keys.forEach(k => { k.下沉 = (k.下沉 || 0) - delta; });
      out.push({ motion: c, changes: [{ channel: '下沉', delta: -delta, text: `整体抬高 ${(delta * body.scale).toFixed(4)} 格` }] }); }
  }
  // Shoulder changes require the author to mark this channel as nonessential to meaning.
  for (const ch of adjustable) if (['左肩外', '右肩外'].includes(ch)) for (const degrees of [1, 2, 3, 4]) {
    const c = clone(m); c.keys.forEach(k => { if (Object.hasOwn(k, ch)) k[ch] += degrees; });
    if (!c.keys.some(k => Object.hasOwn(k, ch))) continue;
    out.push({ motion: c, changes: [{ channel: ch, delta: degrees, text: `${ch}增加 ${degrees}°（作者允许的通道）` }] });
  }
  return out;
}
export function checkMotion(body, { owner, name, motion, adjustable = [], fps = 60 }) {
  const start = performance.now();
  if (!owner?.trim() || !name?.trim() || owner.length > 80 || name.length > 80) throw Error('请填写作者和她起的动作名（各不超过 80 字）');
  if (fps !== 60 && fps !== 120) throw Error('试演帧率只能是 60 或 120');
  validate(motion);
  if (!Array.isArray(adjustable) || adjustable.length > 2 || adjustable.some(ch => !['左肩外', '右肩外'].includes(ch)))
    throw Error('只允许声明左右肩向外的小幅修正');
  const present = new Set(body.parts.map(p => p.role));
  const gaps = ['hand', 'arm', 'body', 'face', 'leg', 'foot'].filter(r => !present.has(r)).map(r => '缺少' + LABEL[r] + '几何');
  if (body.unknown.length) gaps.push('存在未分类的可见几何：' + body.unknown.slice(0, 8).join('、'));
  gaps.push(...missingContext(body, motion));
  let chosen = clone(motion), changes = [], run = rehearse(body, chosen, fps), attempts = 1;
  const originalIssues = clone(run.issues);
  if (!gaps.length && run.issues.length) for (const c of candidates(chosen, body, run, adjustable)) {
    const trial = rehearse(body, c.motion, fps); attempts++;
    if (!trial.issues.length) { chosen = c.motion; changes = c.changes; run = trial; break; }
  }
  const ok = !gaps.length && !run.issues.length;
  const result = { ok, status: ok ? (changes.length ? '已小幅修正并通过' : '通过') : '退回', owner, name, body: body.id,
    contactTolerance: CONTACT,
    // (every stiff accessory, none included, is checked against her legs)
    coverage: PAIRS.filter(([a, b]) => a === 'trinket' ? present.has(b) : present.has(a) && (b === 'ground' || present.has(b))).map(p => p.map(k => LABEL[k]).join('—')),
    geometry: '逐块定向长方体；未模拟院子布料、缝合或 GPU 变形',
    skirt: present.has('skirt') ? '已检查，包括坐躺' : '此身体未提供裙子几何',
    sampling: '离散逐帧试演，含关键时刻、收尾和停住后的起身；不保证帧间连续碰撞',
    exemptions: clone(jointCuts(body).exemptions),
    ...run, attempts, ms: performance.now() - start, gaps, originalIssues, changes, motion: chosen };
  if (ok) proof.set(result, clone({ owner, name, body: body.id, motion: chosen, changes, fps, contactTolerance: CONTACT, coverage: COVERAGE, exemptions: result.exemptions }));
  body.reset();
  return result;
}
export function saveApproved(storage, result) {
  const approved = proof.get(result);
  if (!approved) throw Error('只有本检查器通过的动作才能保存');
  const key = 'leswi-motion-check-v1:' + encodeURIComponent(approved.owner) + ':' + encodeURIComponent(approved.name);
  const value = JSON.stringify({ ...approved, savedAt: new Date().toISOString() });
  storage.setItem(key, value);
  return JSON.parse(value);
}
