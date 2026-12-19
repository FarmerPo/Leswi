import * as THREE from './three/three.module.js';
import { WORLD } from './yard_world.js';
import { makeDoorLeaf, ROOM_M } from './yard_room_things.js';
import { applyPocketDoor, pocketBounds, bindPocketControl } from './yard_pocket_door.js';
import { writeGeometry, readGeometry } from './yard_cache.js';
import { furnitureKind } from './furniture_spec.js';

export function runPocketDoorTests() {
  let checks = 0;
  const check = (ok, name) => { checks++; if (!ok) throw Error(name); };
  const C = Object.fromEntries(['plank', 'plank2', 'plankD', 'brass', 'signFace', 'timberD'].map((k, i) => [k, i + 1]));
  const noop = { G05: { box() {} } }, m = WORLD.metersPerUnit, H = WORLD.house;
  check(furnitureKind('door').envelope[0] === -0.7 && furnitureKind('door').envelope[3] === 0.7, 'front drawing envelope spans the unchanged 1.4 m doorway');
  check(furnitureKind('door', { variant: 'slider' }).envelope[3] === 0.36, 'balcony variant retains its own existing envelope');
  for (let i = 0; i < 4; i++) {
    const z = Math.floor(H.z1 - 0.5) + 1 - H.wall - H.doorIn - 0.03 / m;
    const shape = makeDoorLeaf(noop, C, { x: H.doors[i], y: H.floor, z });
    const scene = new THREE.Scene(), object = new THREE.Group(); scene.add(object);
    const p = { id: `room-${i + 1}-front-0`, object, rect: shape.rect, base: shape.base, shape: shape.info };
    const width = 1.4 / m, mesh = new THREE.Mesh(new THREE.BoxGeometry(width, 2.28 / m, 0.05 / m), new THREE.MeshBasicMaterial());
    mesh.geometry.translate(0, 1.14 / m, 0); object.add(mesh);
    bindPocketControl(p);
    check(p.pocketControl.parent === scene && p.pocketControl.userData.propId === p.id, 'fixed rail/switch is outside moving door and keeps the same interaction');
    check(p.shape.open[0] === width && p.shape.open[2] === 0 && !p.shape.hinge, 'room ' + i + ' has east-only travel and no hinge');
    for (const amount of [0, 0.25, 0.5, 0.75, 1, 0.5, 0]) {
      applyPocketDoor(p, amount); scene.updateMatrixWorld(true);
      const b = pocketBounds(p);
      check(Math.abs(object.position.x - (H.doors[i] + amount * width)) < 1e-8, 'leaf translates, never scales');
      check(object.rotation.y === 0 && object.scale.x === 1 && object.position.z === z, 'no swing, shrink or room-side travel');
      if (amount === 1) {
        check(!object.visible && b[0] > b[2], 'fully open door has no drawing or collision, including east wall/windows');
      } else {
        check(object.visible && Math.abs((b[2] - b[0]) * m - 1.4 * (1 - amount)) < 1e-8, 'collision is exactly the remaining leaf inside the aperture');
        for (const index of mesh.geometry.index.array) {
          const v = new THREE.Vector3().fromBufferAttribute(mesh.geometry.attributes.position, index); mesh.localToWorld(v);
          check(v.x >= p.shape.aperture[0] - 1e-5 && v.x <= p.shape.aperture[1] + 1e-5, 'rendered vertices cannot leave the aperture');
        }
        const ray = new THREE.Raycaster(new THREE.Vector3(p.shape.aperture[0] + width * 0.1, H.floor + 1 / m, z + 0.5 / m), new THREE.Vector3(0, 0, -1));
        check((ray.intersectObject(object, true).length > 0) === (amount < 0.1), 'raycasts agree with the clipped visible leaf');
      }
    }
    // Night/rebake installs a new buffer; onBeforeRender must clip it without changing material.
    applyPocketDoor(p, 0.5);
    const cached = readGeometry(writeGeometry(mesh.geometry));
    cached.computeBoundingBox();
    check(Math.abs(cached.boundingBox.max.x - cached.boundingBox.min.x - width) < 1e-4, 'cache saves the full original door, not a half-open clipped drawing');
    cached.dispose();
    const old = mesh.geometry; mesh.geometry = new THREE.BoxGeometry(width, 2.28 / m, 0.05 / m); mesh.geometry.translate(0, 1.14 / m, 0);
    mesh.onBeforeRender();
    check(mesh.geometry.attributes.position.getX(0) <= 0.00001, 'replacement lighting geometry is clipped too');
    old.dispose();
    applyPocketDoor(p, 0);
    check(Math.abs(mesh.geometry.boundingBox.max.x - mesh.geometry.boundingBox.min.x - width) < 1e-4, 'closing restores the original drawing after clipping/rebake');
    scene.traverse(o => { if (o.isMesh) { o.geometry.dispose(); o.material.dispose(); } });
  }
  check(m === ROOM_M && Math.abs(H.doorW * m - 1.4) < 1e-9, 'room scale and door width are unchanged');
  return { ok: true, checks, rooms: 4, progressSamplesPerRoom: 7 };
}
