// One cutaway room drawn from roomFurniture(): shared by the furniture rehearsal and the fitting page.
import * as THREE from 'three';
import { OrbitControls } from './three/addons/OrbitControls.js';
import { WORLD } from './yard_world.js';
import { mergeFurnitureCells } from './furniture_rehearsal.js';
const m = WORLD.metersPerUnit;

export function makePreviewScene(preview) {
  const scene = new THREE.Scene(); scene.background = new THREE.Color('#17232a');
  scene.add(new THREE.HemisphereLight('#e6f6ff', '#9b8670', 2));
  const sun = new THREE.DirectionalLight('#fff2d8', 2.5); sun.position.set(50, 120, 80); scene.add(sun);
  const renderer = new THREE.WebGLRenderer({ antialias: true }); renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.setSize(innerWidth, innerHeight); document.body.append(renderer.domElement);
  const camera = new THREE.PerspectiveCamera(45, innerWidth / innerHeight, 0.1, 3000);
  camera.position.set(6 / m, 6 / m, 9 / m);
  const controls = new OrbitControls(camera, renderer.domElement); controls.target.set(2 / m, 0.6 / m, 3 / m); controls.update();
  const cube = new THREE.BoxGeometry(1, 1, 1), material = color => new THREE.MeshStandardMaterial({ color, roughness: 0.9 });
  const solid = (size, position, color) => { const mesh = new THREE.Mesh(cube, material(color)); mesh.scale.fromArray(size.map(n => n / m)); mesh.position.fromArray(position.map(n => n / m)); scene.add(mesh); };
  if (preview.room.floor?.pattern !== 'planks') solid([4, 0.08, 6], [2, -0.04, 3], preview.room.floor?.color || '#6a7873');
  if (preview.room.floor?.pattern === 'planks') for (let x = 0; x < 4; x += 0.24)
    solid([Math.min(0.24, 4 - x), 0.08, 6], [x + Math.min(0.24, 4 - x) / 2, -0.04, 3],
      Math.round(x / 0.24) % 3 ? preview.room.floor.color : preview.room.floor.alternate || preview.room.floor.color);
  // Cutaway walls keep both doors, the furniture and the selected access side visible.
  solid([4, 0.18, 0.08], [2, 2.56, -0.04], preview.room.wall);
  for (const item of [...preview.items, ...preview.fixtures]) {
    const group = new THREE.Group(); group.position.set(item.at.x / m, 0, item.at.z / m); group.rotation.y = item.at.rotation; scene.add(group);
    const colors = new Map();
    for (const grid of Object.values(item.grids)) for (const [i, j, k, color] of grid.cells()) {
      const a = [i * grid.s, grid.oy + j * grid.s, k * grid.s];
      if (!colors.has(color)) colors.set(color, []); colors.get(color).push([...a, ...a.map(n => n + grid.s)]);
    }
    for (const [id, cells] of colors) {
      const boxes = mergeFurnitureCells(cells), color = Object.values(preview.palette)[id - 1]?.[0] || '#879591';
      const mesh = new THREE.InstancedMesh(cube, material(color), boxes.length), matrix = new THREE.Matrix4();
      boxes.forEach((b, i) => { matrix.makeScale(b[3] - b[0], b[4] - b[1], b[5] - b[2]); matrix.setPosition((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2); mesh.setMatrixAt(i, matrix); });
      group.add(mesh);
    }
  }
  const line = points => { const g = new THREE.BufferGeometry().setFromPoints(points.map(([x, z]) => new THREE.Vector3(x / m, 0.06 / m, z / m))); scene.add(new THREE.Line(g, new THREE.LineBasicMaterial({ color: '#8de2b4' }))); };
  for (const d of preview.doors) line([[d.center[0] - d.width / 2, d.center[1]], [d.center[0] + d.width / 2, d.center[1]]]);
  addEventListener('resize', () => { renderer.setSize(innerWidth, innerHeight); camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix(); });
  return { scene, renderer, camera, controls, line };
}
