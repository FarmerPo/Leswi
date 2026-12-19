// Nearby movable/switchable lamps add to the existing baked colours in the same draw.
import * as THREE from './three/three.module.js';

// Three cached bakes, ten minutes each. The clock also ticks when drawing is suspended.
export function makeDayClock({ current, change, now = () => performance.now() }) {
  const phases = ['noon', 'dusk', 'night'], period = 600000;
  let due = now() + period, pending = false;
  return {
    reset() { due = now() + period; },
    async tick() {
      if (pending || now() < due) return;
      const count = Math.floor((now() - due) / period) + 1;
      const next = phases[(phases.indexOf(current()) + count) % phases.length];
      pending = true;
      try { if ((await change(next)).ok) due += count * period; }
      finally { pending = false; }
    },
    get due() { return due; }, period,
  };
}

export function makeDynamicLights(scene, meshes, baseMaterial, occlusion = null) {
  const lamps = new Map(), materials = new Map(), states = new Map(), bodies = new Map();
  const maxLights = 4;
  const blockers = { value: null }, origin = { value: new THREE.Vector3() }, size = { value: new THREE.Vector3(1, 1, 1) };
  function setOcclusion(occ) {
    blockers.value?.dispose();
    // Occ stores z fastest; sample the volume as (z,y,x). Keep a snapshot while a
    // furniture bake edits its CPU map, then publish the new map with the geometry.
    const texture = new THREE.Data3DTexture(occ ? occ.a.slice() : new Uint8Array(1), occ?.nz || 1, occ?.ny || 1, occ?.nx || 1);
    texture.format = THREE.RedFormat; texture.type = THREE.UnsignedByteType;
    texture.minFilter = texture.magFilter = THREE.NearestFilter; texture.unpackAlignment = 1; texture.needsUpdate = true;
    blockers.value = texture;
    origin.value.set(occ?.b.x0 || 0, occ?.b.y0 || 0, occ?.b.z0 || 0);
    size.value.set(occ?.nx || 1, occ?.ny || 1, occ?.nz || 1);
  }
  setOcclusion(occlusion);
  function add(id, { object = null, p = [0, 0, 0], c = [1, 0.68, 0.32], r = 40, k = 1, enabled = true } = {}) {
    const lamp = { id, object, p: [...p], c: [...c], r, k, enabled, world: new THREE.Vector3(), glow: object?.getObjectByName('yard:glow') };
    lamps.set(id, lamp); return lamp;
  }
  function materialFor(mesh, sources = null) {
    if (materials.has(mesh)) return materials.get(mesh);
    const body = !!sources, mat = body ? sources[0] : baseMaterial.clone(), count = { value: 0 }, emission = { value: 1 };
    // The shader closes over these live uniforms; cloned metadata must expose the same values too.
    mat.userData.windTime = baseMaterial.userData.windTime;
    mat.userData.timeBlend = baseMaterial.userData.timeBlend;
    const positions = { value: Array.from({ length: maxLights }, () => new THREE.Vector4()) };
    const colors = { value: Array.from({ length: maxLights }, () => new THREE.Vector3()) };
    for (const material of sources || [mat]) {
    const compile = body ? material.onBeforeCompile : baseMaterial.onBeforeCompile;
    const key = material.customProgramCacheKey();
    material.onBeforeCompile = shader => {
      compile.call(material, shader);
      Object.assign(shader.uniforms, { yardLampCount: count, yardLampPositions: positions, yardLampColors: colors, yardEmitterPower: emission,
        yardBlockers: blockers, yardOccOrigin: origin, yardOccSize: size });
      const varyings = 'varying vec3 yardWorld; varying vec3 yardNormal; varying vec3 yardReflectance;\n';
      shader.vertexShader = (body ? '' : 'attribute vec3 yardAlbedo; uniform float yardEmitterPower;\n') + varyings + shader.vertexShader;
      shader.vertexShader = shader.vertexShader.replace('#include <project_vertex>', `
        ${body ? '' : 'if (dot(yardAlbedo, yardAlbedo) == 0.0) vColor.rgb *= yardEmitterPower;'}
        yardWorld = (modelMatrix * vec4(transformed, 1.0)).xyz;
        yardNormal = ${body ? 'inverseTransformDirection(transformedNormal, viewMatrix)' : 'mat3(modelMatrix) * normal'};
        yardReflectance = ${body ? 'vec3(1.0)' : 'yardAlbedo'};
        #include <project_vertex>`);
      shader.fragmentShader = varyings + `uniform int yardLampCount;
        uniform vec4 yardLampPositions[4]; uniform vec3 yardLampColors[4];
        uniform highp sampler3D yardBlockers; uniform vec3 yardOccOrigin; uniform vec3 yardOccSize;
        float yardVisible(vec3 lightPosition) {
          vec3 start = (yardWorld + normalize(yardNormal) * 0.1 - yardOccOrigin) * 0.5;
          vec3 finish = (lightPosition - yardOccOrigin) * 0.5;
          vec3 direction = normalize(finish - start);
          vec3 cell = floor(start), last = floor(finish), stepCell = sign(direction);
          vec3 stride = 1.0 / max(abs(direction), vec3(0.000001));
          vec3 edge = (vec3(0.5) + stepCell * (cell + vec3(0.5) - start)) * stride;
          // Visit each crossed voxel once, including grazing rays through thin walls.
          // The two endpoint cells belong to the receiving surface and lamp housing.
          for (int n = 0; n < 128; n++) {
            if (all(equal(cell, last))) return 1.0;
            if (edge.x <= edge.y && edge.x <= edge.z) { cell.x += stepCell.x; edge.x += stride.x; }
            else if (edge.y <= edge.z) { cell.y += stepCell.y; edge.y += stride.y; }
            else { cell.z += stepCell.z; edge.z += stride.z; }
            if (all(equal(cell, last))) return 1.0;
            if (any(lessThan(cell, vec3(0.0))) || any(greaterThanEqual(cell, yardOccSize))) continue;
            float solid = texture(yardBlockers, ((cell + vec3(0.5)) / yardOccSize).zyx).r * 255.0;
            if (solid > 0.5 && solid < 1.5) return 0.0;
          }
          return 0.0;
        }\n` + shader.fragmentShader;
      shader.fragmentShader = shader.fragmentShader.replace('#include <opaque_fragment>', `
        for (int i = 0; i < 4; i++) {
          if (i >= yardLampCount) break;
          vec3 delta = yardLampPositions[i].xyz - yardWorld;
          float radius = yardLampPositions[i].w;
          float distance2 = dot(delta, delta);
          if (distance2 >= radius * radius) continue;
          float distance = max(sqrt(distance2), 0.001);
          float falloff = 1.0 - distance / radius;
          float facing = max(0.0, dot(delta / distance, normalize(yardNormal)));
          if (facing > 0.0) outgoingLight += ${body ? 'diffuseColor.rgb' : 'yardReflectance'} * yardLampColors[i] * falloff * falloff * facing * yardVisible(yardLampPositions[i].xyz);
        }
        #include <opaque_fragment>`);
    };
    material.customProgramCacheKey = () => key + (body ? '-body-lamps-4-occlusion' : '-yard-sway-lamps-4-occlusion');
    material.userData.lampCount = count;
    material.needsUpdate = true;
    }
    materials.set(mesh, { mat, count, positions, colors, emission });
    return materials.get(mesh);
  }
  const before = scene.onBeforeRender;
  scene.onBeforeRender = function (...args) {
    before.apply(this, args);
    const active = [], emitters = new Map();
    for (const lamp of lamps.values()) {
      if (lamp.glow) lamp.glow.visible = lamp.enabled && lamp.k > 0;
      if (lamp.object) emitters.set(lamp.object, lamp.enabled && lamp.k > 0 ? 1 : 0.15);
      if (!lamp.enabled || lamp.k <= 0 || lamp.r <= 0 || (lamp.object && !lamp.object.visible)) continue;
      lamp.world.fromArray(lamp.p);
      if (lamp.object) lamp.object.localToWorld(lamp.world);
      active.push(lamp);
    }
    const stamp = active.map(l => [l.id, ...l.world, ...l.c, l.r, l.k].join(',')).join(';');
    for (const mesh of [...meshes, ...bodies.keys()]) {
      if (!mesh.visible) continue;
      // Furniture preview owns its temporary material until it commits or cancels.
      const own = materials.get(mesh);
      const body = bodies.get(mesh);
      if (!body && mesh.material !== baseMaterial && mesh.material !== own?.mat) continue;
      const state = states.get(mesh);
      const emission = mesh.geometry.userData.lampSurface ? emitters.get(mesh.parent) ?? 1 : 1;
      const sameShape = state?.geometry === mesh.geometry && state.matrix.equals(mesh.matrixWorld);
      if (sameShape && state.stamp === stamp && state.emission === emission && state.material === mesh.material) continue;
      const box = state?.box || new THREE.Box3();
      if (!sameShape) {
        if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
        box.copy(mesh.geometry.boundingBox).applyMatrix4(mesh.matrixWorld).expandByScalar(body ? 12 : 1);
      }
      const nearby = active.map(l => ({ l, d: box.distanceToPoint(l.world) }))
        .filter(({ l, d }) => d < l.r).sort((a, b) => a.d - b.d).slice(0, maxLights);
      const surface = mesh.geometry.userData.lampSurface;
      if (surface) for (const [name, attribute] of Object.entries(surface)) {
        if (nearby.length || emission !== 1) mesh.geometry.setAttribute(name, attribute); else mesh.geometry.deleteAttribute(name);
      }
      if (!body && !nearby.length && emission === 1) mesh.material = baseMaterial;
      else {
        const data = materialFor(mesh); data.count.value = nearby.length;
        data.emission.value = emission;
        nearby.forEach(({ l }, i) => {
          data.positions.value[i].set(l.world.x, l.world.y, l.world.z, l.r);
          data.colors.value[i].fromArray(l.c).multiplyScalar(l.k * 2);
        });
        if (!body) mesh.material = data.mat;
      }
      states.set(mesh, { stamp, geometry: mesh.geometry, matrix: sameShape ? state.matrix : mesh.matrixWorld.clone(), box, material: mesh.material, emission });
    }
  };
  return { add, get: id => lamps.get(id), remove: id => lamps.delete(id), maxLights, setOcclusion,
    addBody(mesh, sources = [mesh.material]) {
      bodies.set(mesh, sources); materialFor(mesh, sources);
    },
    get active() { return [...lamps.values()].filter(l => l.enabled && l.k > 0 && l.r > 0).length; } };
}
