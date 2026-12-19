// Framework-owned companion declarations, never inferred from proximity or saved child transforms.
import * as THREE from './three/three.module.js';

export function makePropGroups(items, metersPerUnit) {
  const byId = new Map(items.map(p => [p.id, p])), owners = new Map(), sets = new Map(), bindings = [];
  const axis = new THREE.Vector3(0, 1, 0);
  for (const root of items) if (root.moveGroup?.length) {
    const group = [root], heading = root.placement?.rotation ?? root.desk?.yaw ?? 0;
    for (const row of root.moveGroup) {
      const child = byId.get(row.id);
      if (!child || child === root || child.fixed || child.book || child.moveGroup?.length || owners.has(child) ||
          !Array.isArray(row.at) || row.at.length !== 3 || !row.at.every(Number.isFinite) || !Number.isFinite(row.rotation ?? 0))
        throw Error('配套家具定义不正确：' + root.id);
      const offset = new THREE.Vector3(...row.at).divideScalar(metersPerUnit).applyAxisAngle(axis, heading);
      // Meshes and seat metadata already contain their recipe heading; object.rotation is only the saved delta.
      const childHeading = child.placement?.rotation ?? 0;
      bindings.push({ root, child, offset, turn: heading + (row.rotation ?? 0) - childHeading });
      owners.set(child, root); group.push(child);
    }
    sets.set(root, group);
  }
  const owner = p => owners.get(p) || p;
  const members = p => sets.get(owner(p)) || [p];
  function sync() {
    for (const { root, child, offset, turn } of bindings) {
      root.object.updateWorldMatrix(true, false);
      const point = root.object.localToWorld(offset.clone());
      if (child.object.parent) child.object.parent.worldToLocal(point);
      child.object.position.copy(point);
      child.object.rotation.set(0, root.object.rotation.y + turn, 0);
    }
  }
  return { owner, members, locked: p => owners.has(p), same: (a, b) => owner(a) === owner(b), sync };
}
