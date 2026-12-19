// Fitting page (user, 11-17): try a new outfit, hairstyle or trinket on its own before it goes into the home.
// Same springs (soft_sim.js), same furniture shapes and the same verdict as the rehearsal; nothing here is saved.
import * as THREE from 'three';
import { WORLD } from './yard_world.js';
import { makePreviewScene } from './preview_scene.js';
import { roomFurniture, bindPreviewDesk, checkDeskMotion } from './furniture_rehearsal.js';
import { collisionBody, visibleMotionParts } from './motion_check_body.js';
import { makeSoftSim } from './soft_sim.js';
import { play, update, stop, bodyBox } from './motion.js';
import { penetration } from './motion_check.js';
import { MOTIONS, DESK_TYPING } from './motions_lib.js';
import { softFurnitureBoxes, nearbyFurniture, isSoftPart, softToleranceMetres } from './soft_obstacles.js';
import { judgedForDepth } from './soft_verdict.js';
const $ = id => document.getElementById(id), m = WORLD.metersPerUnit, q = new URLSearchParams(location.search);
const index = Math.max(0, Math.min(3, Number(q.get('room') || 3) - 1)), file = q.get('style') || 'furniture_codex.js';
const bodyFile = q.get('body') || 'Claude_v5f.bbmodel';
for (const [name, value] of [['room', index + 1], ['style', file], ['body', bodyFile]]) document.querySelector(`[name=${name}]`).value = value;
const lib = { ...MOTIONS, 桌前打字: DESK_TYPING, 安静站立: { layer: 'base', kind: 'words', len: 1, loop: true, keys: [{ t: 0 }] } };
const percent = n => Math.round(n * 100) + '%', cm = n => (n * 100).toFixed(1) + ' 厘米';

export function describeVerdict(r) {
  const v = r.softVerdict, lines = [(v.ok ? '过' : '不过') + '（' + r.body.replace(/\.bbmodel$/, '') + '）'];
  for (const [phase, p] of Object.entries(v.phases))
    lines.push(`${phase}：深穿模 ${percent(p.share)}${p.ok ? '' : '，超过 10%'}` + (p.worst ? `；最深 ${p.worst.part} 碰 ${p.worst.furniture} ${cm(p.worst.depth)}` : ''));
  lines.push(v.brokenCount ? `甩出 ${v.brokenCount} 次：` + v.broken.slice(0, 3).map(b => `${b.phase} ${b.part}`).join('、') : '没有甩出');
  lines.push(v.jitter.length ? '停下后还在抖：' + v.jitter.slice(0, 3).map(j => j.part).join('、') : '停下后不抖');
  lines.push('', '身体本身（不算衣服）：家具 ' + (r.collision.ok ? '没碰' : '碰了 ' + r.collision.issues.length + ' 处') +
    '，自身 ' + (r.selfCollision.ok ? '没穿' : '穿了 ' + r.selfCollision.issues.length + ' 处') + '，手 ' + (r.contact.ok ? '碰到键盘' : '没碰准键盘'));
  lines.push('只量了方块位置；显卡推开后的网格看不看得见，还要拖着画面看。');
  return lines.join('\n');
}

try {
  if (!/^[a-zA-Z0-9_-]+\.bbmodel$/.test(bodyFile)) throw Error('身体文件要放在 codex_sf 文件夹里，名字以 .bbmodel 结尾');
  if (!/^(?:furniture_styles\/)?[a-zA-Z0-9_-]+\.js$/.test(file)) throw Error('请选择院子目录里的外形文件');
  const style = await import('./' + file), preview = roomFurniture(index, style);
  const desk = preview.items.find(p => p.kind === 'desk');
  if (!desk) throw Error('这间房没有书桌，换一间试');
  const softSim = makeSoftSim({ metersPerUnit: m });
  const person = await softSim.load(bodyFile, new THREE.Vector3());
  const body = collisionBody(person, visibleMotionParts(person), bodyFile);
  body.softSim = softSim;
  const softBoxes = softFurnitureBoxes(preview.items, m), softParts = body.parts.filter(isSoftPart);
  const { scene, renderer, camera, controls } = makePreviewScene(preview);
  scene.add(person.wrap);

  // Collision shapes: furniture as the springs see it (green), every swinging cuboid (orange, red when deep this frame).
  // Only the 12 box edges are drawn; triangle wireframes of a thousand cuboids read as a solid lump.
  const EDGES = [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]];
  const outline = count => {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(count * 72), 3));
    geometry.setAttribute('color', new THREE.BufferAttribute(new Float32Array(count * 72), 3));
    const lines = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.55, depthTest: false }));
    lines.renderOrder = 2; lines.frustumCulled = false; lines.visible = false; scene.add(lines); return lines;
  };
  const corner = new THREE.Vector3(), corners = Array.from({ length: 8 }, () => new THREE.Vector3());
  const place = (lines, i, { c, axes, half }, color) => {
    for (let k = 0; k < 8; k++) corners[k].copy(c).addScaledVector(axes[0], (k & 1 ? 1 : -1) * half[0])
      .addScaledVector(axes[1], (k & 2 ? 1 : -1) * half[1]).addScaledVector(axes[2], (k & 4 ? 1 : -1) * half[2]);
    const p = lines.geometry.attributes.position.array, rgb = lines.geometry.attributes.color.array;
    EDGES.forEach(([a, b], e) => [a, b].forEach((k, j) => { const at = (i * 24 + e * 2 + j) * 3; corner.copy(corners[k]).toArray(p, at); color.toArray(rgb, at); }));
  };
  const green = new THREE.Color('#8de2b4'), orange = new THREE.Color('#f0a54a'), red = new THREE.Color('#ff3b30');
  const furnitureShapes = outline(softBoxes.length), partShapes = outline(Math.max(1, softParts.length));
  softBoxes.forEach((b, i) => place(furnitureShapes, i, b, green));
  function drawParts() {
    const near = person.furnitureBoxes || softBoxes;
    softParts.forEach((part, i) => {
      const a = bodyBox(part), tolerance = softToleranceMetres(part), judged = judgedForDepth(part);
      let deep = judged && -a.min.y * m > tolerance;
      if (judged) for (const b of near) if (!deep && penetration(a, b) * m > tolerance) deep = true;
      place(partShapes, i, a, deep ? red : orange);
    });
    partShapes.geometry.attributes.position.needsUpdate = partShapes.geometry.attributes.color.needsUpdate = true;
  }
  $('shapes').onchange = () => { furnitureShapes.visible = partShapes.visible = $('shapes').checked; if (partShapes.visible) drawParts(); };
  if (q.get('shapes') === '1') { $('shapes').checked = true; $('shapes').onchange(); }

  let start = 0, playing = false;
  const intro = `${bodyFile.replace(/\.bbmodel$/, '')}：会摆动的部件 ${softParts.length} 块；家具碰撞形状 ${softBoxes.length} 块。`;
  function reset() {
    body.reset(); bindPreviewDesk(body, desk.at, preview.items);
    play(body.rig, '安静站立', lib, 0);
    person.words = update(body.rig, 0, lib) || {};
    person.furnitureBoxes = nearbyFurniture(person, softBoxes, m);
    softSim.step(person, 0, 0, true);
    playing = false;
  }
  reset(); $('result').textContent = intro;
  // Look at her from the open middle of the room, not from behind a curtain.
  const at = person.wrap.position, middle = new THREE.Vector3(2 / m, 0, 3 / m).sub(at).setY(0).normalize();
  controls.target.set(at.x, 0.8 / m, at.z); camera.position.copy(at).addScaledVector(middle, 2.4 / m).setY(1.5 / m); controls.update();
  $('play').onclick = () => { reset(); start = performance.now() / 1000; play(body.rig, '桌前打字', lib, 0); playing = true; };
  $('stand').onclick = () => stop(body.rig, performance.now() / 1000 - start);
  async function judge() {
    for (const b of ['play', 'stand', 'judge']) $(b).disabled = true;
    $('result').textContent = intro + '\n\n正在判定：坐下、打字、起身，再停 1.5 秒看抖不抖……';
    await new Promise(resolve => requestAnimationFrame(() => setTimeout(resolve)));
    try {
      const r = checkDeskMotion(body, preview.items);
      $('result').innerHTML = ''; const head = document.createElement('b');
      head.className = r.softVerdict.ok ? 'pass' : 'fail'; head.textContent = r.softVerdict.ok ? '过' : '不过';
      $('result').append(intro + '\n\n', head, '\n' + describeVerdict(r).split('\n').slice(1).join('\n'));
      $('report').textContent = JSON.stringify({ ok: true, body: r.body, softParts: softParts.length, furnitureShapes: softBoxes.length, softVerdict: r.softVerdict, summary: describeVerdict(r) });
      window.__fitting.result = r;
    } catch (e) {
      $('result').textContent = '判定没做完：' + e.message;
      $('report').textContent = JSON.stringify({ ok: false, error: e.stack });
    } finally {
      reset(); for (const b of ['play', 'stand', 'judge']) $(b).disabled = false;
      document.body.dataset.fittingDone = 'true';
    }
  }
  $('judge').onclick = judge;
  for (const b of ['play', 'stand', 'judge']) $(b).disabled = false;

  let last = performance.now() / 1000;
  const render = () => {
    const now = performance.now() / 1000, dt = Math.min(1 / 60, Math.max(0, now - last)); last = now;
    if (playing) {
      const seconds = now - start;
      person.words = update(body.rig, seconds, lib) || {};
      person.furnitureBoxes = nearbyFurniture(person, softBoxes, m);
      softSim.step(person, dt, seconds);
    }
    if (partShapes.visible) drawParts();
    controls.update(); renderer.render(scene, camera); requestAnimationFrame(render);
  }; render();
  window.__fitting = { ready: true, body, preview, softBoxes, softParts, scene, camera, controls, judge };
  document.body.dataset.fittingReady = 'true';
  if (q.get('judge') === '1') judge();
} catch (e) {
  $('result').textContent = '打开失败：' + e.message;
  $('report').textContent = JSON.stringify({ ok: false, error: e.stack });
  document.body.dataset.fittingReady = 'failed'; document.body.dataset.fittingDone = 'true';
}
