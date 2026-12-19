// Check a seat's actual motion before reserving it. No renderer or persistence is involved.
import * as THREE from './three/three.module.js';
import { play, update, stop, bodyBox, penetration } from './motion.js';
import { inspectFrame } from './motion_check.js';
import { visibleMotionParts } from './motion_check_body.js';

export function seatAction(person, seat) {
  return person.seatMotions?.[seat.userData.kind] || seat.userData.motion || '坐下';
}
export function cushionFacing(base, items, fallback, metersPerUnit, bounds) {
  const table = items.filter(p => p.shape?.kind === 'lowtable').map(p => p.object.getWorldPosition(new THREE.Vector3()))
    .filter(p => p.distanceTo(base) * metersPerUnit < 1.5 && (!bounds ||
      (p.x >= bounds[0] && p.z >= bounds[1] && p.x <= bounds[2] && p.z <= bounds[3])))
    .sort((a, b) => a.distanceToSquared(base) - b.distanceToSquared(base))[0];
  return table ? Math.atan2(base.x - table.x, base.z - table.z) : fallback;
}
export function checkSeatMotion(person, seat, lib, obstacles, { metersPerUnit, bounds } = {}) {
  const rig = person.rig, name = seatAction(person, seat), motion = lib[name];
  if (!motion || !Number.isFinite(motion.len) || motion.len <= 0) return { ok: false, reason: '座位动作缺失，暂时不能坐' };
  const saved = [], state = { layers: rig.layers, soft: rig.soft, last: rig._lastNow, chair: person.chair, active: rig.seizaActive, ended: rig.seizaEnded };
  person.wrap.traverse(bone => saved.push({ bone, p: bone.position.clone(), q: bone.quaternion.clone() }));
  const parts = person.motionParts ||= visibleMotionParts(person);
  if (parts.some(p => p.role === 'unknown')) return { ok: false, reason: '身体有尚未分类的可见部位，暂时不能检查坐起' };
  if (rig.seatCheckBody?.parts !== parts) rig.seatCheckBody = { person, parts, rig, restWorld: rig.restWorld, scale: rig.hipY };
  const body = rig.seatCheckBody, sweep = new THREE.Box3();
  const start = seat.getWorldPosition(new THREE.Vector3()), face = seat.userData.face ??
    new THREE.Euler().setFromQuaternion(seat.getWorldQuaternion(new THREE.Quaternion()), 'YXZ').y;
  const floor = seat.localToWorld(seat.userData.sit.clone()).y - seat.userData.surfaceHeight;
  try {
    person.wrap.position.copy(start); person.wrap.rotation.y = face; person.chair = seat;
    rig.layers = {}; rig.soft = {}; delete rig._lastNow;
    const motions = { ...lib, __seatBase: { kind: 'words', layer: 'base', len: 1, loop: true, keys: [{ t: 0 }] } };
    play(rig, '__seatBase', motions, 0); play(rig, name, motions, 0);
    const stopAt = motion.len + 0.6, end = stopAt + motion.len / 1.5 + 0.4;
    let stopped = false;
    for (let frame = 0; frame <= Math.ceil(end * 60); frame++) {
      const t = frame / 60;
      if (!stopped && t >= stopAt) { stop(rig, stopAt); stopped = true; }
      update(rig, t, motions); person.wrap.updateMatrixWorld(true);
      if (inspectFrame(body).length) return { ok: false, reason: '这具身体的座位动作穿模，请先检查动作' };
      for (const part of parts) {
        const box = bodyBox(part); sweep.expandByPoint(box.min); sweep.expandByPoint(box.max);
        if (box.min.y < floor - 0.001 / metersPerUnit) return { ok: false, reason: '坐起时衣摆、尾巴或身体会穿进地板，请换个位置' };
        if (bounds && (box.min.x < bounds[0] || box.min.z < bounds[1] || box.max.x > bounds[2] || box.max.z > bounds[3]))
          return { ok: false, reason: '坐起时身体、衣摆或尾巴会碰墙，请把坐垫挪开一些' };
        for (const obstacle of obstacles) if (penetration(box, obstacle) > 0.02 / metersPerUnit)
          return { ok: false, reason: '坐起时会碰到' + obstacle.name + '，请留出空间' };
      }
    }
    return { ok: true, sweep };
  } catch (error) {
    return { ok: false, reason: '这具身体暂时无法检查坐起，请先检查身体和动作', detail: error.message };
  } finally {
    for (const { bone, p, q } of saved) { bone.position.copy(p); bone.quaternion.copy(q); }
    rig.layers = state.layers; rig.soft = state.soft; rig._lastNow = state.last; rig.seizaActive = state.active; rig.seizaEnded = state.ended;
    person.chair = state.chair; person.wrap.updateMatrixWorld(true);
  }
}

export function bodyObstacle(person, label) {
  const bounds = new THREE.Box3(), parts = person.motionParts ||= visibleMotionParts(person);
  person.wrap.updateMatrixWorld(true);
  for (const p of parts) { const b = bodyBox(p); bounds.expandByPoint(b.min); bounds.expandByPoint(b.max); }
  return obstacleBox(label, bounds);
}

export function obstacleBox(name, box) {
  return { name, min: box.min.clone(), max: box.max.clone(), c: box.getCenter(new THREE.Vector3()),
    half: box.getSize(new THREE.Vector3()).multiplyScalar(0.5).toArray(),
    axes: [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1)] };
}
