// Independent first step of member vision. No home events, model calls or automatic polling.
import * as THREE from 'three';
import { eyeLocal, headlessRanges } from './yard_input.js';

export function makeMemberLook({ scene, renderer = null }) {
  const ownRenderer = !renderer;
  renderer ||= new THREE.WebGLRenderer({ antialias: true });
  const camera = new THREE.PerspectiveCamera(75, 4 / 3, 0.1, 3000);
  const prepared = new WeakMap();
  let busy = false, disposed = false;

  async function take(person, { width = 512, height = Math.round(width * 3 / 4) } = {}) {
    const began = performance.now();
    if (disposed || busy) throw Error('视角相机已关闭或正在拍摄');
    if (![width, height].every(n => Number.isInteger(n) && n >= 64 && n <= 1024)) throw Error('图片边长须在 64 到 1024 像素之间');
    const head = person.byName.Head;
    let P = prepared.get(person);
    if (!P) {
      const eye = eyeLocal(person, null);
      if (!eye) throw Error('没有找到这个成员的眼睛位置');
      const ahead = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), person.rig.facing.z < 0 ? 0 : Math.PI);
      P = { eye, offset: person.rig.rest.Head.mq.clone().invert().multiply(ahead), ranges: headlessRanges(person) };
      prepared.set(person, P);
    }
    busy = true;
    const target = new THREE.WebGLRenderTarget(width, height);
    target.texture.colorSpace = THREE.SRGBColorSpace;
    const previous = renderer.getRenderTarget(), viewport = renderer.getViewport(new THREE.Vector4());
    const scissor = renderer.getScissor(new THREE.Vector4()), scissorTest = renderer.getScissorTest();
    const ranges = P.ranges.map(r => [r.geo, { ...r.geo.drawRange }]);
    let restored = false;
    try {
      scene.updateMatrixWorld(true);
      camera.position.copy(head.localToWorld(P.eye.clone()));
      camera.quaternion.copy(head.getWorldQuaternion(new THREE.Quaternion())).multiply(P.offset);
      camera.aspect = width / height; camera.updateProjectionMatrix(); camera.updateMatrixWorld(true);
      for (const r of P.ranges) r.geo.setDrawRange(0, r.keep);
      renderer.setRenderTarget(target); renderer.setViewport(0, 0, width, height); renderer.setScissorTest(false);
      renderer.render(scene, camera);
      const pixels = new Uint8Array(width * height * 4);
      renderer.readRenderTargetPixels(target, 0, 0, width, height, pixels);
      const canvas = document.createElement('canvas'); canvas.width = width; canvas.height = height;
      const ctx = canvas.getContext('2d'), image = ctx.createImageData(width, height);
      for (let y = 0; y < height; y++) image.data.set(pixels.subarray((height - y - 1) * width * 4, (height - y) * width * 4), y * width * 4);
      ctx.putImageData(image, 0, 0);
      const small = document.createElement('canvas'); small.width = 64; small.height = 48;
      const sampleCtx = small.getContext('2d', { willReadFrequently: true });
      sampleCtx.drawImage(canvas, 0, 0, 64, 48);
      const sample = sampleCtx.getImageData(0, 0, 64, 48).data;
      const pose = { position: camera.position.toArray(), rotation: camera.quaternion.toArray(), aspect: camera.aspect };
      const syncMs = performance.now() - began;
      // Restore shared draw state before the asynchronous browser encoder yields to the yard's next frame.
      restore();
      const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.85));
      if (!blob) throw Error('视角图片编码失败');
      return { blob, canvas, sample, pose, width, height, bytes: blob.size, syncMs, totalMs: performance.now() - began };
    } finally {
      restore(); target.dispose(); busy = false;
    }
    function restore() {
      if (restored) return;
      restored = true;
      for (const [geo, range] of ranges) geo.setDrawRange(range.start, range.count);
      renderer.setRenderTarget(previous); renderer.setViewport(viewport); renderer.setScissor(scissor); renderer.setScissorTest(scissorTest);
    }
  }
  return { take, dispose() { if (busy) throw Error('拍摄完成后才能关闭相机'); disposed = true; if (ownRenderer) renderer.dispose(); } };
}

// Compare low-resolution RGB, preserving brightness changes. Fine pixel noise and isolated moving leaves are ignored.
// Compare against the last accepted scene, not every frame, so a slow dusk can accumulate into a visible change.
export function compareLooks(before, after) {
  const a = before.pose, b = after.pose;
  const distance = new THREE.Vector3(...a.position).distanceTo(new THREE.Vector3(...b.position));
  const angle = new THREE.Quaternion(...a.rotation).angleTo(new THREE.Quaternion(...b.rotation));
  if (distance > 0.1 || angle > Math.PI / 90 || a.aspect !== b.aspect) return { comparable: false, changed: null, reason: '视角改变' };
  const tiles = new Float64Array(48);
  let sum = 0, changedPixels = 0;
  for (let y = 0; y < 48; y++) for (let x = 0; x < 64; x++) {
    const i = (y * 64 + x) * 4;
    const delta = (Math.abs(before.sample[i] - after.sample[i]) + Math.abs(before.sample[i + 1] - after.sample[i + 1]) + Math.abs(before.sample[i + 2] - after.sample[i + 2])) / (3 * 255);
    sum += delta; tiles[(y >> 3) * 8 + (x >> 3)] += delta / 64;
    if (delta > 24 / 255) changedPixels++;
  }
  const mean = sum / 3072, fraction = changedPixels / 3072, peak = Math.max(...tiles);
  return { comparable: true, changed: mean > 0.006 && (fraction >= 0.025 || peak >= 0.09), mean, fraction, peak };
}

export function saveLook(shot, filename = '看一眼.jpg') {
  const url = URL.createObjectURL(shot.blob), link = document.createElement('a');
  link.href = url; link.download = filename; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
