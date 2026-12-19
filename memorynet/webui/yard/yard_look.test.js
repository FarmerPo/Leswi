import * as THREE from 'three';
import { makeMemberLook, compareLooks, saveLook } from './yard_look.js';

export async function runLookChecks(win, preview = () => {}) {
  const check = (ok, name) => { if (!ok) throw Error(name); checks++; };
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const raf = () => new Promise(r => win.requestAnimationFrame(r));
  let checks = 0;
  while (!win.__ready) await wait(50);
  win.__pause = true;
  const scene = win.__world.group.parent, people = win.__people;
  const observer = people[0], other = people[1], W = win.__world;
  const setupAt = performance.now(), look = makeMemberLook({ scene }), setupMs = performance.now() - setupAt;
  const poses = people.map(p => [p, p.wrap.position.clone(), p.wrap.quaternion.clone()]);
  const wasVisible = other.wrap.visible;
  try {
    // A real open lawn: all bodies, lights, distant scenery and foliage come from the production page.
    const nodes = win.__yardNav.nodes.filter(n => n.on === 'grass');
    const spot = nodes.find(n => W.standAt(n.pos.x, n.pos.z - 90, 8).ok) || nodes[0];
    check(!!spot, 'open lawn found');
    observer.wrap.position.copy(spot.pos); observer.wrap.rotation.set(0, observer.rig.facing.z < 0 ? 0 : Math.PI, 0);
    other.wrap.visible = false;
    scene.updateMatrixWorld(true);
    const gaps = async frames => {
      let last = await raf(); const out = [];
      for (let i = 0; i < frames; i++) { const now = await raf(); out.push(now - last); last = now; }
      return out;
    };
    const baseline = await gaps(20), sizes = [], images = [];
    async function measuredShot(options) {
      let last = await raf(), sampling = true; const intervals = [];
      const frame = now => { if (!sampling) return; intervals.push(now - last); last = now; win.requestAnimationFrame(frame); };
      win.requestAnimationFrame(frame);
      try {
        const shot = await look.take(observer, options);
        await raf(); await raf();
        return { shot, frameMs: Math.max(...intervals) };
      } finally { sampling = false; }
    }
    const initial = await measuredShot(), firstShot = initial.shot;
    const first = { width: firstShot.width, height: firstShot.height, syncMs: firstShot.syncMs, totalMs: firstShot.totalMs, bytes: firstShot.bytes, frameMs: initial.frameMs };
    let chosen;
    for (const width of [320, 512, 768]) {
      const samples = [];
      for (let i = 0; i < 6; i++) {
        const { shot, frameMs } = await measuredShot({ width });
        samples.push({ syncMs: shot.syncMs, totalMs: shot.totalMs, bytes: shot.bytes, frameMs });
        check(shot.blob.type === 'image/jpeg' && shot.bytes > 1000, 'encoded JPEG');
        const bitmap = await createImageBitmap(shot.blob);
        check(bitmap.width === width && bitmap.height === width * 3 / 4, 'decoded image dimensions'); bitmap.close();
        if (i === 5) {
          preview(shot); images.push({ width, data: shot.canvas.toDataURL('image/jpeg', 0.85) });
          if (width === 512) chosen = shot;
        }
      }
      sizes.push({ width, height: width * 3 / 4, firstAtSize: samples[0], warm: samples.slice(1) });
    }
    const eye = (await import('./yard_input.js')).eyeLocal(observer, null);
    check(new THREE.Vector3(...chosen.pose.position).distanceTo(observer.byName.Head.localToWorld(eye)) < 1e-5, 'camera at actual eye');
    const view = new THREE.Vector3(0, 0, -1).applyQuaternion(new THREE.Quaternion(...chosen.pose.rotation));
    const facing = observer.rig.facing.clone().applyQuaternion(observer.wrap.quaternion).normalize();
    check(view.dot(facing) > 0.95, 'camera faces with the member');
    const originalRange = { ...observer.mesh.geometry.drawRange };
    await wait(600);
    const still = compareLooks(chosen, await look.take(observer));
    check(still.comparable && !still.changed, 'same place later stays unchanged');
    W.stepWind(2); const wind = compareLooks(chosen, await look.take(observer));
    check(wind.comparable && !wind.changed, 'foliage motion alone is ignored');
    const noisy = { ...chosen, sample: chosen.sample.map((v, i) => i % 4 === 3 ? v : Math.min(255, v + (i % 3) - 1)) };
    check(!compareLooks(chosen, noisy).changed, 'tiny pixel noise is ignored');
    other.wrap.visible = true;
    const front = observer.wrap.position.clone().addScaledVector(facing, 85);
    const side = new THREE.Vector3(facing.z, 0, -facing.x);
    for (let i = 0; i <= 20; i++) { other.wrap.position.copy(front).addScaledVector(side, 80 * (1 - i / 20)); await raf(); }
    const arrivedShot = await look.take(observer), arrived = compareLooks(chosen, arrivedShot);
    preview(arrivedShot); images.push({ width: '有人走近', data: arrivedShot.canvas.toDataURL('image/jpeg', 0.85) });
    check(arrived.comparable && arrived.changed, 'person arriving changes the scene');
    other.wrap.position.copy(front).addScaledVector(facing, -200);
    const behind = compareLooks(chosen, await look.take(observer));
    check(!behind.changed, 'person behind observer does not change the view');
    const startTime = win.__yardTime.current;
    await win.__yardTime.prepare(); await win.__yardTime.set('night');
    const nightShot = await look.take(observer), night = compareLooks(chosen, nightShot);
    preview(nightShot); images.push({ width: '天黑', data: nightShot.canvas.toDataURL('image/jpeg', 0.85) });
    check(night.comparable && night.changed, 'nightfall changes brightness');
    await win.__yardTime.set(startTime);
    observer.byName.Head.rotation.y += 0.3;
    const turned = compareLooks(chosen, await look.take(observer)); observer.byName.Head.rotation.y -= 0.3;
    check(!turned.comparable && turned.changed === null, 'changed viewpoint is reported separately');
    check(observer.mesh.geometry.drawRange.start === originalRange.start && observer.mesh.geometry.drawRange.count === originalRange.count, 'own body draw range restored');
    let bad = false;
    try { await look.take(observer, { width: 0 }); } catch { bad = true; }
    check(bad, 'invalid image size refused');
    for (const p of people.slice(1)) {
      const shot = await look.take(p), eye = (await import('./yard_input.js')).eyeLocal(p, null);
      check(new THREE.Vector3(...shot.pose.position).distanceTo(p.byName.Head.localToWorld(eye)) < 1e-5, 'each member has her own eye position');
    }
    // Reusing the yard renderer must restore its viewport/target before yielding, even on failure.
    const renderer = new THREE.WebGLRenderer(), shared = makeMemberLook({ scene, renderer });
    const target = new THREE.WebGLRenderTarget(20,20);
    renderer.setRenderTarget(target); renderer.setViewport(1,2,12,13); renderer.setScissor(3,4,8,9); renderer.setScissorTest(true);
    try {
      const promise = shared.take(observer);
      check(renderer.getRenderTarget() === target && renderer.getViewport(new THREE.Vector4()).equals(new THREE.Vector4(1,2,12,13)), 'target and viewport restored before encoding yields');
      check(renderer.getScissorTest() && renderer.getScissor(new THREE.Vector4()).equals(new THREE.Vector4(3,4,8,9)), 'scissor restored');
      let overlap = false; try { await shared.take(observer); } catch { overlap = true; }
      check(overlap, 'overlapping shots refused');
      renderer.setViewport(2,3,10,11); await promise;
      check(renderer.getViewport(new THREE.Vector4()).equals(new THREE.Vector4(2,3,10,11)), 'encoder completion does not overwrite the next yard frame');
      const render = renderer.render; renderer.render = () => { throw Error('injected GPU failure'); };
      let failed = false; try { await shared.take(observer); } catch { failed = true; } finally { renderer.render = render; }
      check(failed && renderer.getRenderTarget() === target && observer.mesh.geometry.drawRange.count === originalRange.count, 'GPU failure restores renderer and body');
      shared.dispose(); renderer.render(scene, win.__cam);
      check(renderer.getRenderTarget() === target, 'disposing a shared camera leaves its renderer usable');
    } finally { target.dispose(); renderer.dispose(); }
    return { checks, setupMs, first, baseline: { medianMs: baseline.sort((a,b)=>a-b)[10], worstMs: Math.max(...baseline) }, sizes, comparisons: { still, wind, arrived, behind, night, turned }, images };
  } finally {
    for (const [p, position, quaternion] of poses) { p.wrap.position.copy(position); p.wrap.quaternion.copy(quaternion); }
    other.wrap.visible = wasVisible;
    look.dispose();
  }
}

// The standalone test page calls into the iframe's own realm: WebGL checks typed-array constructors by realm.
window.__memberLookTest = { makeMemberLook, runLookChecks, saveLook };
