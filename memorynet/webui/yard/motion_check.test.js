import * as THREE from 'three';
import { blockBody } from './motion_check_body.js';
import { checkMotion, inspectFrame, saveApproved, penetration, COVERAGE } from './motion_check.js';
import { MOTIONS } from './motions_lib.js';
import { play, update } from './motion.js';

const FILES = ['Claude_v5f.bbmodel', 'GPT_priest_sf.bbmodel', 'Codex_v4p_kf.bbmodel', 'DeepSeek_v3p_rf.bbmodel'];
export async function runMotionChecks() {
  let checks = 0;
  const assert = (condition, label) => { checks++; if (!condition) throw Error(label); };
  const rejects = (fn, label) => { let threw = false; try { fn(); } catch { threw = true; } assert(threw, label); };
  const makeBox = (center, half, angle = 0) => {
    const q = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), angle);
    const axes = [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1)].map(v => v.applyQuaternion(q));
    const c = new THREE.Vector3(...center), bb = new THREE.Box3();
    for (const x of [-1, 1]) for (const y of [-1, 1]) for (const z of [-1, 1])
      bb.expandByPoint(new THREE.Vector3(x * half[0], y * half[1], z * half[2]).applyQuaternion(q).add(c));
    return { c, axes, half, min: bb.min, max: bb.max };
  };
  assert(Math.abs(penetration(makeBox([0, 0, 0], [2, 2, 2]), makeBox([0, 0, 0], [1, 1, 1])) - 3) < 1e-8, 'contained limb must have full escape depth');
  assert(penetration(makeBox([0, 0, 0], [1, 1, 1]), makeBox([2, 0, 0], [1, 1, 1])) === 0, 'touching is not penetration');
  assert(penetration(makeBox([0, 0, 0], [2, 1, 0.1], Math.PI / 4), makeBox([0, 0, 1.8], [2, 1, 0.1], Math.PI / 4)) === 0,
    'overlapping AABBs with separated rotated shapes must not collide');
  const rows = [], repairs = [];
  let firstData;
  for (const file of FILES) {
    const raw = await (await fetch('./codex_sf/' + file)).text();
    const hash = [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(raw)))].map(v => v.toString(16).padStart(2, '0')).join('');
    const data = JSON.parse(raw), body = blockBody(data, hash);
    firstData ||= data;
    assert(!body.unknown.length, file + ': unclassified geometry: ' + body.unknown.slice(0, 8));
    for (const role of ['hand', 'arm', 'body', 'face', 'skirt', 'leg', 'foot'])
      assert(body.parts.some(p => p.role === role), file + ': missing ' + role);
    for (const name of ['挥手', '点头', '拍手', '托腮', '伸懒腰', '坐下', '躺下', '趴地上']) {
      // Seat position is a per-body test fixture, not a body-specific collision rule.
      const chair = new THREE.Group(); chair.position.set(0, body.scale * 0.48, 0);
      chair.userData.sit = new THREE.Vector3(); body.person.chair = chair;
      const original = JSON.stringify(MOTIONS[name]);
      const r = checkMotion(body, { owner: file.split('_')[0], name, motion: MOTIONS[name] });
      assert(JSON.stringify(MOTIONS[name]) === original, 'checker must not mutate the authored library');
      assert(r.frames >= MOTIONS[name].len * 60, 'every motion frame including endpoints must run');
      assert(r.coverage.includes('腿—裙子') && r.skirt.includes('坐躺'), 'sitting/lying must retain skirt checks');
      assert(Number.isFinite(r.ms), 'timing');
      assert(r.exemptions.length > 0 && r.exemptions.every(e => e.excludedLength > 0 && e.remainingLength >= 0), 'joint connection exclusions reported');
      if (name === '点头') {
        assert(!r.issues.some(i => i.a === 'arm' && i.b === 'body' && /^(Left|Right)Arm\//.test(i.part)), file + ': neutral shoulders must not be penetration: ' + JSON.stringify(r.issues));
        {
          assert(r.ok, file + ': real-body nod must pass');
          const saved = saveApproved(localStorage, r);
          const key = 'leswi-motion-check-v1:' + encodeURIComponent(r.owner) + ':' + encodeURIComponent(r.name);
          assert(JSON.parse(localStorage.getItem(key)).body === body.id && saved.name === name, 'real-body approval reaches browser storage');
          assert(saved.contactTolerance === 1 && saved.exemptions.length === r.exemptions.length, 'saved approval retains one-block standard and connection exclusion scope');
        }
        if (file.startsWith('GPT')) {
          const motion = JSON.parse(original); motion.keys.forEach(k => { k.右肩外 = -13; });
          const before = JSON.stringify(motion);
          const repaired = checkMotion(body, { owner: r.owner, name: '点头时肩部微调', motion, adjustable: ['右肩外'] });
          repairs.push(repaired);
          assert(repaired.ok && repaired.attempts > 1 && repaired.changes.some(c => c.channel === '右肩外'), 'real-body tiny shoulder error must be numerically repaired: ' + JSON.stringify(repaired));
          assert(JSON.stringify(motion) === before && repaired.motion.keys.every(k => k.右肩外 === -13 + repaired.changes[0].delta), 'repair changes only the allowed shoulder number');
          assert(saveApproved(localStorage, repaired).name === repaired.name, 'repaired real-body motion can save');
          const deepMotion = JSON.parse(original); deepMotion.keys.forEach(k => { k.右肩外 = -22; });
          const distal = checkMotion(body, { owner: r.owner, name: '肩部远端穿入', motion: deepMotion });
          assert(!distal.ok && distal.issues.some(i => i.a === 'arm' && i.b === 'body' && i.depth > 1 &&
            distal.exemptions.some(e => e.part === i.part && e.against === i.against && e.remainingLength > 0)), 'distal upper arm folding over one block into its attached torso still rejected');
        }
      }
      rows.push({ file, ...r, parts: Object.fromEntries(['hand', 'arm', 'body', 'face', 'skirt', 'leg', 'foot'].map(role =>
        [role, body.parts.filter(p => p.role === role).length])) });
      assert(r.contactTolerance === 1 && r.issues.every(i => i.depth > 1 && /[\u4e00-\u9fff]/.test(i.partLabel) && /[\u4e00-\u9fff]/.test(i.againstLabel)), 'one-block standard and Chinese part labels');
      assert(new Set(r.issues.map(i => JSON.stringify([i.part, i.against]))).size === r.issues.length, 'report each named pair once');
    }
  }
  // Deterministic geometry fixtures attached to the real skeleton: independent of incidental asset collisions.
  const body = blockBody(firstData, 'fixture-shape');
  const part = (role, bone, center, size) => ({ role, bone, name: role, matrix: new THREE.Matrix4().makeTranslation(...center), size: new THREE.Vector3(...size) });
  const root = new THREE.Group();
  const hand = part('hand', root, [0, 10, 0], [2, 2, 2]), skin = part('body', root, [0, 10, 0], [4, 4, 4]);
  const old = body.parts;
  for (const [a, b] of [['hand', 'body'], ['hand', 'face'], ['hand', 'skirt'], ['arm', 'body'], ['arm', 'face'], ['arm', 'skirt'], ['leg', 'skirt']]) {
    body.parts = [{ ...hand, role: a }, { ...skin, role: b }];
    assert(inspectFrame(body).some(h => h.a === a && h.b === b), a + ' into ' + b);
    for (const distance of [2.5, 2, 1.99]) {
      body.parts[1] = { ...skin, role: b, matrix: new THREE.Matrix4().makeTranslation(distance, 10, 0) };
      assert((inspectFrame(body).length > 0) === (distance < 2), a + '/' + b + ': allow up to exactly one block, reject above');
    }
  }
  body.parts = [part('leg', root, [0, 10, 0], [2, 2, 2]), part('skirt', root, [1.95, 10, 0], [2, 2, 2])];
  assert(inspectFrame(body).length === 0, 'slight leg/skirt contact allowed');
  body.parts[1].matrix.makeTranslation(0.99, 10, 0);
  assert(inspectFrame(body).length > 0, 'deep leg/skirt penetration rejected even for thin cloth');
  body.parts = [part('foot', root, [0, -1, 0], [1, 1, 1])];
  assert(inspectFrame(body).some(h => h.b === 'ground'), 'all foot corners checked against ground');
  for (const depth of [0.5, 1, 1.01]) {
    body.parts[0].matrix.makeTranslation(0, 0.5 - depth, 0);
    assert((inspectFrame(body).length > 0) === (depth > 1), 'floor uses the same one-block boundary');
  }
  body.parts = [hand, skin, { ...skin, name: 'second-body', matrix: new THREE.Matrix4().makeTranslation(0, 10, 0.1) }];
  const pairReport = checkMotion(body, { owner: '测试', name: '逐对报告', motion: { len: 0.1, keys: [{ t: 0 }] } });
  assert(pairReport.issues.length === 2 && pairReport.issues.every(i => i.a === 'hand' && i.b === 'body'), 'two concrete pairs of the same roles both reported');
  body.parts = old;
  const request = { owner: '作者甲', name: '她起的名字', motion: { kind: 'words', len: 0.1, keys: [{ t: 0, 头点: 1 }, { t: 0.1, 头点: 0 }] } };
  rejects(() => checkMotion(body, { ...request, motion: { ...request.motion, len: NaN } }), 'nonfinite length');
  rejects(() => checkMotion(body, { ...request, motion: { len: 1, keys: [{ t: 0, 右肩前: '坏值' }] } }), 'nonnumeric joint');
  rejects(() => checkMotion(body, { ...request, motion: { len: 1, keys: [{ t: 0, 不存在: 3 }] } }), 'unknown channel');
  rejects(() => checkMotion(body, { ...request, adjustable: ['头点'] }), 'meaning-bearing joints cannot be auto-adjusted');
  rejects(() => saveApproved(localStorage, { ok: true }), 'forged approval');
  const memory = new Map(), storage = { setItem(k, v) { memory.set(k, v); } };
  // Deliberately separate all role geometry to test the entire approval/save path with a known clear body.
  body.parts = ['hand', 'arm', 'body', 'face', 'skirt', 'leg', 'foot'].map((role, i) => part(role, root, [i * 100, 10, 0], [1, 1, 1]));
  const clear = checkMotion(body, request);
  assert(clear.ok && clear.frames > 6 && clear.coverage.length === COVERAGE.length, 'clear full coverage motion accepted');
  clear.owner = '冒名'; clear.motion.keys[0].头点 = 99;
  const saved = saveApproved(storage, clear);
  assert(saved.owner === request.owner && saved.name === request.name && saved.motion.keys[0].头点 === 1, 'save immutable approved snapshot with original author/name');
  saveApproved(storage, checkMotion(body, { ...request, owner: '作者乙' }));
  assert(memory.size === 2, 'same motion name belongs separately to each author');
  body.unknown.push('未映射身体');
  const unknown = checkMotion(body, request);
  assert(!unknown.ok && unknown.gaps.length > 0, 'unknown visible shapes fail closed');
  rejects(() => saveApproved(storage, unknown), 'refused motion cannot save');
  body.unknown = [];
  const noSeat = checkMotion(body, { ...request, motion: MOTIONS.坐下 });
  assert(!noSeat.ok && noSeat.gaps.some(g => g.includes('座面')), 'no seat must not silently accept');
  const noPartner = checkMotion(body, { ...request, motion: MOTIONS.牵手 });
  assert(!noPartner.ok && noPartner.gaps.some(g => g.includes('对方')), 'no partner must not silently accept');
  // A foot fixed to AllBody exceeds one block of sinking at its far corner, missed by the sampled sole.
  body.reset();
  body.rig.sole = { Left: [new THREE.Vector3(0, 100, 0)], Right: [new THREE.Vector3(0, 100, 0)] };
  const neutral = { base: { kind: 'words', layer: 'base', len: 1, loop: true, keys: [{ t: 0 }] } };
  play(body.rig, 'base', neutral, 0); update(body.rig, 0, neutral); body.person.wrap.updateMatrixWorld(true);
  const probe = part('foot', body.rig.b.AllBody, [10, -body.rig.b.AllBody.getWorldPosition(new THREE.Vector3()).y - 0.495, 0], [1, 1, 1]);
  body.parts[6] = probe;
  const floorRequest = { ...request, motion: { len: 0.1, layer: 'base', keys: [{ t: 0, 全身侧翻: 0 }, { t: 0.1, 全身侧翻: 0.1 }] } };
  const fixed = checkMotion(body, floorRequest);
  assert(fixed.ok && fixed.changes.some(c => c.channel === '下沉'), 'tiny floor error repaired by numeric height only: ' + JSON.stringify(fixed));
  assert(request.motion.keys[0].下沉 === undefined, 'repair never mutates author input');
  probe.matrix.elements[13] -= 5;
  const deep = checkMotion(body, floorRequest);
  assert(!deep.ok && deep.attempts === 1 && deep.issues.some(i => i.frame >= 0), 'large error returned with frame/body part');
  assert(!deep.changes.length, 'failed repair keeps original');
  const future = JSON.parse(JSON.stringify(firstData));
  for (const g of future.groups) { g.name = g.name.replace(/Claude/g, 'Imported'); g.origin = g.origin.map(v => v * 1.4); }
  for (const e of future.elements) for (const key of ['from', 'to', 'origin']) if (e[key]) e[key] = e[key].map(v => v * 1.4);
  const imported = blockBody(future, 'new-imported-body');
  assert(!imported.unknown.length && imported.parts.length === old.length, 'new body names and sizes use same shape rules');
  assert(Math.abs(imported.scale / body.scale - 1.4) < 1e-6, 'new body uses its own geometry scale');
  const futureResult = checkMotion(imported, request);
  assert(futureResult.ok && futureResult.contactTolerance === 1 && futureResult.coverage.includes('腿—裙子'), 'new imported body keeps the fixed one-block standard and complete checks');
  // Exercise the production page with disposable authors and browser storage.
  const page = document.createElement('iframe'); page.src = './motion_checker.html';
  await new Promise((resolve, reject) => { page.onload = resolve; page.onerror = reject; document.body.append(page); });
  try {
    const ui = page.contentDocument, field = id => ui.getElementById(id);
    assert(field('owner').value === '', 'production author field starts empty');
    field('owner').value = '界面测试作者'; field('body').value = 'GPT_priest_sf.bbmodel';
    for (const name of ['点头', '肩部远端穿入']) {
      const motion = JSON.parse(JSON.stringify(MOTIONS.点头));
      if (name !== '点头') motion.keys.forEach(k => { k.右肩外 = -22; });
      field('name').value = name; field('motion').value = JSON.stringify(motion); field('check').click();
      const deadline = performance.now() + 10000;
      while (field('check').disabled && performance.now() < deadline) await new Promise(resolve => setTimeout(resolve, 20));
      assert(!field('check').disabled, 'production page finishes checking');
      const text = field('result').textContent;
      assert(text.includes('差 1 格以内') && text.includes('检查部位：') && text.includes('关节连接豁免：'), 'production page shows standard, coverage and separate exemptions');
      assert(text.includes('胳膊') || text.includes('上臂'), 'production page uses Chinese part names');
      if (name !== '点头') assert(/第 \d+ 帧（.*秒）：(?:左|右)?(?:上臂|前臂|胳膊)/.test(text), 'production issue lines start with Chinese part names');
      assert(field('save').disabled === (name !== '点头'), 'production page accepts nod and rejects deep distal collisions');
    }
  } finally { page.remove(); }
  return { ok: true, checks, rows, repairs };
}
