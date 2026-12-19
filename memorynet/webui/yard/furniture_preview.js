import * as THREE from 'three';
import { WORLD } from './yard_world.js';
import { makePreviewScene } from './preview_scene.js';
import { roomFurniture, checkPreviewRoom, bindPreviewDesk, checkDeskMotion, walkingWidth, BODY_FILES } from './furniture_rehearsal.js';
import { collisionBody, visibleMotionParts } from './motion_check_body.js';
import { makeSoftSim } from './soft_sim.js';
import { play, update, stop } from './motion.js';
import { MOTIONS, DESK_TYPING } from './motions_lib.js';
import { softFurnitureBoxes, nearbyFurniture } from './soft_obstacles.js';
const $ = id => document.getElementById(id), m = WORLD.metersPerUnit, q = new URLSearchParams(location.search);
const index = Math.max(0, Math.min(3, Number(q.get('room') || 3) - 1)), file = q.get('style') || 'furniture_codex.js';
document.querySelector('[name=room]').value = index + 1; document.querySelector('[name=style]').value = file;
const lib = { ...MOTIONS, 桌前打字: DESK_TYPING, 安静站立: { layer: 'base', kind: 'words', len: 1, loop: true, keys: [{ t: 0 }] } };
try {
  if (!/^(?:furniture_styles\/)?[a-zA-Z0-9_-]+\.js$/.test(file)) throw Error('请选择院子目录里的外形文件');
  const style = await import('./' + file), preview = roomFurniture(index, style);
  const softSim = makeSoftSim({ metersPerUnit: m });
  const bodies = [];
  for (const file of BODY_FILES) {
    const person = await softSim.load(file, new THREE.Vector3());
    const body = collisionBody(person, visibleMotionParts(person), file);
    body.softSim = softSim; bodies.push(body);
  }
  const softBoxes = softFurnitureBoxes(preview.items, m);
  const bodyWidths = bodies.map(walkingWidth), placement = checkPreviewRoom(preview, Math.max(...bodyWidths));
  const { scene, renderer, camera, controls, line } = makePreviewScene(preview);
  if (placement.path) line(placement.path);
  for (const body of bodies) { scene.add(body.person.wrap); body.person.wrap.visible = false; }
  const desk = preview.items.find(p => p.kind === 'desk'); let active, start = 0, playing = false;
  const placementText = () => '房间摆放：' + (placement.ok ? '通过' : '未通过') + '\n检查身宽：' + Math.max(...bodyWidths).toFixed(3) + ' 米（含衣物）\n环境灯：' + preview.lights + ' / 4\n' +
    [...placement.issues.map(i => i.reason), ...preview.geometry.flatMap(g => g.issues.map(i => g.id + '：' + i.reason))].join('\n');
  function select() {
    for (const b of bodies) b.person.wrap.visible = false;
    active = bodies[Number($('body').value)]; active.person.wrap.visible = true; active.reset();
    delete active.person.softObstacles;
    if (desk) bindPreviewDesk(active, desk.at, preview.items); else active.person.wrap.position.set(2 / m, 0, 3 / m);
    play(active.rig, '安静站立', lib, 0);
    active.person.words = update(active.rig, 0, lib) || {};
    active.person.furnitureBoxes = nearbyFurniture(active.person, softBoxes, m);
    softSim.step(active.person, 0, 0, true);
    start = performance.now() / 1000; playing = false;
    $('result').textContent = placementText();
  }
  $('body').onchange = select; select();
  $('play').disabled = $('stand').disabled = $('check').disabled = !desk;
  $('play').onclick = () => { select(); start = performance.now() / 1000; play(active.rig, '桌前打字', lib, 0); playing = true; };
  $('stand').onclick = () => stop(active.rig, performance.now() / 1000 - start);
  $('check').onclick = async () => {
    $('check').disabled = true; $('result').textContent = '正在检查四具身体……';
    await new Promise(resolve => requestAnimationFrame(resolve));
    try {
      const results = bodies.map(body => checkDeskMotion(body, preview.items));
      window.__furniturePreview.results = results;
      $('result').textContent = placementText() + '\n\n' + results.map(r => r.body.split('_')[0] + '：\n手接触 ' + (r.contact.ok ? '通过' : '失败') +
        '；最差 ' + (r.contact.worstError * 1000).toFixed(2) + ' 毫米\n家具穿模 ' + (r.collision.ok ? '通过' : '失败 ' + r.collision.issues.length + ' 项') +
        '；身体穿模 ' + (r.selfCollision.ok ? '通过' : '失败 ' + r.selfCollision.issues.length + ' 项') +
        '\n硬饰物碰家具 ' + (!r.accessoryCollision.blockingIssues.length ? '通过' : '失败 ' + r.accessoryCollision.blockingIssues.length + ' 项') +
        '；硬部位穿地 ' + (!r.floor.blockingIssues.length ? '通过' : '失败') + '；座面支撑 ' + (r.seatSupport.ok ? '通过' : '失败') +
        '\n衣物碰家具 ' + r.clothCollision.issues.length + ' 项、自身 ' + r.clothCollision.selfIssues.length + ' 项（超过数值线；画面待确认）' +
        '\n软饰物碰家具 ' + (r.accessoryCollision.issues.length - r.accessoryCollision.blockingIssues.length) + ' 项；软部位穿地 ' + (r.floor.issues.length - r.floor.blockingIssues.length) + ' 项（仅报告）' +
        '\n帧间跳变 ' + r.instability.length + ' 帧（数值记录，非观感验收）' +
        '\n软部位判定 ' + (r.softVerdict.ok ? '通过' : '不通过') + '：深穿模 ' + Object.entries(r.softVerdict.phases).map(([k, p]) => k + ' ' + Math.round(p.share * 100) + '%').join('、') +
        '（每个动作不超过 10%）；甩出 ' + r.softVerdict.brokenCount + ' 次；停下后抖动 ' + r.softVerdict.jitter.length + ' 处' +
        '\n硬部位与接触检查：' + (r.ok ? '通过' : '未通过') + '；软部位仅报告，2厘米及尾巴和发梢3厘米线保留；画面是否可见待确认').join('\n\n');
      selectAfterCheck();
    } catch (e) { $('result').textContent = '检查未完成：' + e.stack; }
    finally { $('check').disabled = false; }
  };
  function selectAfterCheck() { select(); }
  let lastSoft = performance.now() / 1000;
  const render = () => {
    const now = performance.now() / 1000, dt = Math.min(1 / 60, Math.max(0, now - lastSoft)); lastSoft = now;
    if (playing) {
      const seconds = performance.now() / 1000 - start;
      active.person.words = update(active.rig, seconds, lib) || {};
      active.person.furnitureBoxes = nearbyFurniture(active.person, softBoxes, m);
      softSim.step(active.person, dt, seconds);
    }
    controls.update(); renderer.render(scene, camera); requestAnimationFrame(render);
  }; render();
  window.__furniturePreview = { ready: true, softSim, preview, placement, bodies, bodyWidths, camera, renderer, scene, controls };
  document.body.dataset.furnitureReady = 'true';
} catch (e) { $('result').textContent = '打开失败：' + e.stack; document.body.dataset.furnitureReady = 'failed'; }
