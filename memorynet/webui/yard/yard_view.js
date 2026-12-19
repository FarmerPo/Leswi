// The view: renderer, lights, camera and its controls. Taken out of dyn.html as it was (2026-11-05, roadmap 77:
// split only, nothing changed) -- taking the photo is to hook in here. Called at the same point dyn.html set them up.
import * as THREE from 'three';
import { OrbitControls } from './three/addons/OrbitControls.js';
import { makeYardInput } from './yard_input.js';
export function makeView(scene, yard) {
  const renderer = new THREE.WebGLRenderer({ antialias: true }); renderer.setPixelRatio(1); renderer.setSize(innerWidth, innerHeight); document.body.appendChild(renderer.domElement);
  scene.add(new THREE.HemisphereLight('#ffffff', '#555', 1.6)); const sun = new THREE.DirectionalLight('#fff', 2.2); sun.position.set(-30, 80, 60); scene.add(sun);
  const camera = new THREE.PerspectiveCamera(30, innerWidth / innerHeight, 0.1, 3000); camera.position.set(0, 60, 230);
  const controls = new OrbitControls(camera, renderer.domElement); controls.target.set(0, 22, 0); controls.update();
  addEventListener('resize', () => { camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix(); renderer.setSize(innerWidth, innerHeight); });
  const input = yard ? makeYardInput(scene, camera, controls, renderer.domElement, yard) : null;
  return { renderer, sun, camera, controls, input };
}
