// Locked front-door rail: eastward translation, aperture-only drawing/raycast and collision.
// Geometry comes exclusively from draw('door'); no owner can supply motion or a wall pocket.
import * as THREE from './three/three.module.js';
const originals = new WeakMap();
export function pocketBounds(p) {
  const [west, east] = p.shape.aperture, travel = p.shape.open[0] * (p.pocketAmount || 0);
  const left = Math.max(west, p.rect[0] + travel), right = Math.min(east, p.rect[2] + travel);
  return left >= right - 1e-8 ? [Infinity, Infinity, -Infinity, -Infinity] : [left, p.rect[1], right, p.rect[3]];
}
function clipMesh(mesh, p) {
  const geo = mesh.geometry, pos = geo.getAttribute('position');
  if (!pos || !geo.index) return;
  let saved = originals.get(geo);
  if (!saved) { saved = { positions: pos.array.slice(), indices: geo.index.array.slice() }; originals.set(geo, saved); geo.userData.pocketSource = saved; }
  const [west, east] = p.shape.aperture;
  // Framework front leaves are axis-aligned voxel boxes. Clamp crossing faces; drop outside triangles.
  // This clips drawing AND raycasts, without modifying shaders, materials, colours or owner boxes.
  mesh.updateWorldMatrix(true, false);
  const low = mesh.worldToLocal(new THREE.Vector3(west, 0, 0)).x;
  const high = mesh.worldToLocal(new THREE.Vector3(east, 0, 0)).x;
  if (saved.low === low && saved.high === high) return;
  saved.low = low; saved.high = high;
  const src = saved.positions, kept = [];
  for (let i = 0; i < src.length; i += 3) pos.array[i] = Math.max(low, Math.min(high, src[i]));
  for (let i = 0; i < saved.indices.length; i += 3) {
    const ids = saved.indices.subarray(i, i + 3), xs = Array.from(ids, id => src[id * 3]);
    if (Math.max(...xs) < low || Math.min(...xs) > high) continue;
    kept.push(...ids);
  }
  geo.setIndex(kept); pos.needsUpdate = true;
  geo.computeBoundingBox(); geo.computeBoundingSphere();
}
export function applyPocketDoor(p, amount) {
  if (!Number.isFinite(amount) || amount < 0 || amount > 1) throw Error('推拉门进度必须在 0 到 1');
  p.pocketAmount = amount;
  p.object.position.set((p.rect[0] + p.rect[2]) / 2 + p.shape.open[0] * amount, p.base, (p.rect[1] + p.rect[3]) / 2);
  p.object.rotation.set(0, 0, 0); p.object.scale.set(1, 1, 1);
  p.object.visible = amount < 1;
  if (amount === 1) return; // Hidden, not destructively collapsed; cold-open caches retain a complete leaf.
  p.object.traverse(mesh => {
    if (!mesh.isMesh) return;
    if (!mesh.userData.pocketClip) {
      mesh.userData.pocketClip = true;
      const prior = mesh.onBeforeRender;
      // Lighting can replace geometry later. Clip the new geometry once, not every frame.
      mesh.onBeforeRender = function(...args) { clipMesh(mesh, p); prior?.apply(this, args); };
    }
    clipMesh(mesh, p);
  });
}
export function bindPocketControl(p) {
  if (p.pocketControl || !p.object.parent) return;
  const [west, east] = p.shape.aperture, m = (east - west) / 1.4;
  const root = p.pocketControl = new THREE.Group(); root.name = p.id + ':locked-rail'; root.userData.propId = p.id;
  const material = new THREE.MeshBasicMaterial({ color: '#655548' });
  const z = (p.rect[1] + p.rect[3]) / 2;
  const add = (w, h, d, x, y, zz) => { const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material); mesh.position.set(x, y, zz); root.add(mesh); };
  add(east - west, 0.015 * m, 0.04 * m, (west + east) / 2, p.base + p.shape.height + 0.008 * m, z);
  // A fixed two-sided jamb switch remains reachable when the entire leaf is hidden.
  add(0.05 * m, 0.10 * m, 0.09 * m, west - 0.025 * m, p.base + 1.0 * m, z);
  // The gallery-side switch must be on the OUTER wall face, not buried inside the recessed jamb.
  if (Number.isFinite(p.controlZ)) add(0.05 * m, 0.10 * m, 0.09 * m, west - 0.025 * m, p.base + 1.0 * m, p.controlZ);
  p.object.parent.add(root);
}

export async function animatePocketDoor(p, sync) {
  const target = p.pocketAmount, from = p.pocketPrevious ?? target;
  if (from === target) return;
  const start = performance.now();
  await new Promise(resolve => {
    const step = now => {
      const t = Math.min(1, (now - start) / 240);
      applyPocketDoor(p, from + (target - from) * (t * t * (3 - 2 * t)));
      sync();
      if (t < 1) requestAnimationFrame(step); else resolve();
    };
    applyPocketDoor(p, from); sync(); requestAnimationFrame(step);
  });
}
