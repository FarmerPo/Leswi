import * as THREE from './three/three.module.js';
import { bodyBox, penetration } from './motion.js';
import { softFurnitureBoxes, nearbyFurniture, springFurniture, measureSoftParts, isSoftPart, softToleranceMetres, SOFT_GPU_PUSH, SOFT_MAX_STEP_METRES, SOFT_MAX_TURN_DEGREES } from './soft_obstacles.js';
import { blockBody } from './motion_check_body.js';
import { inspectFrame } from './motion_check.js';

export async function runFurnitureRehearsalTests() {
  let checks = 0;
  const assert = (ok, why) => { checks++; if (!ok) throw Error(why); };
  const wrap = new THREE.Group(), hip = new THREE.Bone(), hair = new THREE.Bone();
  wrap.add(hip); hip.add(hair); hair.name = 'Test_Hair_Back_0'; hair.position.set(0, 2, 0);
  const part = { bone: hair, role: 'accessory', name: 'hair/block', matrix: new THREE.Matrix4().makeTranslation(0, -1, 0), size: new THREE.Vector3(0.2, 2, 0.2) };
  const body = { wrap, motionParts: [part] }, anchor = hair.position.clone(), size = part.size.clone();
  const chairParts = softFurnitureBoxes([{ kind: 'chair', id: 'chair', at: { x: 0, z: 0 } }], 1);
  const boxes = [{ name:'fixture',min:new THREE.Vector3(-0.23,0,-0.23),max:new THREE.Vector3(0.23,0.88,0.23), c:new THREE.Vector3(0,0.44,0),axes:[new THREE.Vector3(1,0,0),new THREE.Vector3(0,1,0),new THREE.Vector3(0,0,1)],half:[0.23,0.44,0.23] }];
  wrap.updateMatrixWorld(true);
  assert(chairParts.length===6 && chairParts.filter(b=>b.seat).length===1,'chair exposes seat, back and four separate legs');
  assert(penetration(bodyBox(part), boxes[0]) > 0.1, 'fixture begins inside the furniture');
  const limited = measureSoftParts(body, { metersPerUnit: 1, seconds: 0 });
  assert(hair.quaternion.equals(new THREE.Quaternion()), 'pose smoothing must not run a second CPU furniture projection');
  assert(limited.pushStepMetres <= SOFT_MAX_STEP_METRES && limited.pushTurnDegrees <= SOFT_MAX_TURN_DEGREES, 'budget the first frame too');
  assert(penetration(bodyBox(part), boxes[0]) > 0.01, 'retain residual contact instead of snapping out in one frame');
  assert(hair.position.equals(anchor) && part.size.equals(size), 'keep anchor, segment length and block dimensions');
  assert(hip.quaternion.equals(new THREE.Quaternion()), 'never move the rigid parent');
  assert(hair.quaternion.equals(new THREE.Quaternion()), 'remove constraint before the next animation frame');
  hair.position.y = 1.5; delete body.softObstacles;
  wrap.updateMatrixWorld(true);
  assert(bodyBox(part).min.y < -0.49, 'floor fixture actually penetrates');
  const ground = measureSoftParts(body, { metersPerUnit: 1, seconds: 1 });
  assert(ground.pushStepMetres <= SOFT_MAX_STEP_METRES && ground.pushTurnDegrees <= SOFT_MAX_TURN_DEGREES, 'floor correction shares the same frame budget');
  assert(bodyBox(part).min.y < 0, 'a deep floor fixture must not force a large instantaneous fold');
  assert(hair.position.y === 1.5 && part.size.equals(size), 'floor correction never raises the attachment or shrinks a strand');
  const tip = new THREE.Bone(); tip.name = 'Test_Hair_Back_1'; tip.position.set(0, -2, 0); hair.add(tip);
  const child = { ...part, bone: tip, name: 'hair/tip', size: new THREE.Vector3(0.2, 1, 0.2), matrix: new THREE.Matrix4().makeTranslation(0, -0.5, 0), _box: null };
  body.motionParts.push(child); delete body.softObstacles;
  measureSoftParts(body, { metersPerUnit: 1, seconds: 2 });
  for (let frame = 1; frame <= 90; frame++) {
    const row = measureSoftParts(body, { metersPerUnit: 1, seconds: 2 + frame / 60 });
    assert(row.maxStepMetres <= SOFT_MAX_STEP_METRES + 1e-9 && row.maxTurnDegrees <= SOFT_MAX_TURN_DEGREES + 1e-9, 'cap the entire connected chain, including descendant corners');
  }
  assert(tip.position.equals(new THREE.Vector3(0, -2, 0)), 'keep the connected child length during ancestor floor correction');
  const at = { x: 3, y: 0.7, z: 4, rotation: Math.PI / 2 };
  const canonical = softFurnitureBoxes([{ kind: 'desk', id: 'desk', at }], 0.5)[0];
  const object = new THREE.Group(); object.position.set(5, 1.4, 7);
  const live = { id: 'desk', object, rect: [4, 6, 6, 8], base: 1.4,
    placement: { kind: 'desk', origin: [6, 1.4, 8], rotation: Math.PI / 2 } };
  const actual = softFurnitureBoxes([live], 0.5)[0];
  assert(canonical.c.distanceTo(actual.c) < 1e-9, 'live baked origin equals independent canonical origin');
  assert(canonical.min.distanceTo(actual.min) < 1e-9 && canonical.max.distanceTo(actual.max) < 1e-9, 'rotated envelopes use identical units and bounds');
  object.position.x += 2;
  assert(Math.abs(softFurnitureBoxes([live], 0.5)[0].c.x - actual.c.x - 2) < 1e-9, 'moving furniture updates the collider');
  assert(isSoftPart(part) && !isSoftPart({ ...part, role: 'body' }), 'rigid parts cannot enter the elastic solver');
  body.furnitureBoxes = nearbyFurniture(body, boxes, 1);
  assert(body.furnitureBoxes.length === 1, 'nearby furniture joins the original spring colliders');
  assert(nearbyFurniture(body, boxes, 1) === body.furnitureBoxes, 'stationary people reuse the nearby selection');
  const candidates = body.furnitureNeighborhood.candidates;
  wrap.position.x = 0.4;
  nearbyFurniture(body, boxes, 1);
  assert(body.furnitureNeighborhood.candidates === candidates, 'walking inside the conservative margin does not rescan the layout');
  wrap.position.x = 0.6;
  nearbyFurniture(body, boxes, 1);
  assert(body.furnitureNeighborhood.candidates !== candidates, 'leaving the half-metre margin refreshes the candidates');
  const previousNear = body.furnitureNeighborhood.near, newLayout = boxes.slice();
  assert(nearbyFurniture(body, newLayout, 1) !== previousNear && body.furnitureNeighborhood.boxes === newLayout, 'layout identity invalidates the neighborhood');
  const edgeBody = { wrap: new THREE.Group() }, edgeBox = { min: new THREE.Vector3(2.2, 0, 0), max: new THREE.Vector3(2.4, 1, 1) };
  assert(nearbyFurniture(edgeBody, [edgeBox], 1).length === 0, 'cache margin cannot consume a GPU collider slot');
  const edgeLayout = edgeBody.furnitureNeighborhood.boxes, edgeCandidates = edgeBody.furnitureNeighborhood.candidates;
  edgeBody.wrap.position.x = 0.3;
  assert(nearbyFurniture(edgeBody, edgeLayout, 1)[0] === edgeBox && edgeBody.furnitureNeighborhood.candidates === edgeCandidates, 'approaching a cached candidate includes it without a full-layout rescan');
  wrap.position.x = 100;
  assert(nearbyFurniture(body, boxes, 1).length === 0, 'open ground has no furniture collision work');
  wrap.position.x = 0;
  assert(softToleranceMetres({ ...part, role: 'body' }) === 0.001, 'rigid geometry retains its one-millimetre line');
  assert(softToleranceMetres(part) === 0.02 && softToleranceMetres(child) === 0.03, 'hair roots use two centimetres, tips three');
  const tail = new THREE.Bone(); tail.name = 'Test_Tail_0';
  assert(softToleranceMetres({ ...part, bone: tail }) === 0.03, 'the tail uses the user-approved three-centimetre line');
  const fixtureRoot = new THREE.Group(), fixture = { person: { wrap: fixtureRoot }, rig: { b: {} }, parts: [] };
  const m = 1.6 / 46.96566;
  for (const limit of [0.02, 0.03]) for (const offset of [-0.001, 0, 0.001]) {
    fixture.parts = ['hand', 'skirt'].map((role, i) => ({ role, name: role, bone: fixtureRoot,
      matrix: new THREE.Matrix4().makeTranslation(i ? 2 - (limit + offset) / m : 0, 3, 0), size: new THREE.Vector3(2, 2, 2) }));
    assert((inspectFrame(fixture, (limit + 1e-9) / m).length > 0) === (offset > 0), 'convert metres before classifying contact below, at and above the user line');
    assert(inspectFrame(fixture).length === 0, 'the existing general motion checker keeps its default tolerance');
  }
  const h = new THREE.Vector3(0, 2, 0), next = new THREE.Vector3(0.05, 0.4, 0);
  const joint = { len: next.distanceTo(h), prev: next.clone() }, startTip = next.clone(), velocity = next.clone().sub(joint.prev);
  springFurniture(body, joint, next, h, 1, 1 / 60, 1);
  assert(next.distanceTo(startTip) > 0, 'the original spring loop actually projects an embedded endpoint');
  assert(next.distanceTo(startTip) <= SOFT_MAX_STEP_METRES + 1e-9 && h.clone().sub(next).angleTo(h.clone().sub(startTip)) <= SOFT_MAX_TURN_DEGREES * Math.PI / 180 + 1e-9, 'spring fallback respects distance and turn limits');
  assert(next.clone().sub(joint.prev).distanceTo(velocity) < 1e-9, 'furniture projection cannot add rebound velocity');
  for (let tick = 0; tick < 10; tick++) springFurniture(body, joint, next, h, 1, 1 / 60, 1);
  assert(next.distanceTo(startTip) <= SOFT_MAX_STEP_METRES + 1e-9, 'spring catch-up shares the display-frame budget');
  const rootJoint = { b: hair, len: joint.len, prev: startTip.clone() }, childJoint = { b: tip, len: joint.len, prev: startTip.clone() };
  body.joints = [rootJoint, childJoint];
  const rootNext = startTip.clone(), childNext = startTip.clone();
  springFurniture(body, rootJoint, rootNext, h, 1, 1 / 60, 2);
  springFurniture(body, childJoint, childNext, h, 1, 1 / 60, 2);
  assert(rootNext.distanceTo(startTip) > 0 && childNext.equals(startTip), 'connected spring joints share one correction budget, including descendant reach');
  delete body.joints;
  assert(SOFT_GPU_PUSH.includes('uSoftWorld') && SOFT_GPU_PUSH.includes('uSoftLocal') && SOFT_GPU_PUSH.includes('uSoftFloor'), 'GPU pass works in world space and returns to mesh space');
  assert(SOFT_GPU_PUSH.includes('uSoftPushLimit') && SOFT_GPU_PUSH.includes('uSoftDir[k]'), 'GPU fallback is small and holds its contact direction');
  for (const file of ['Claude_v5f.bbmodel', 'GPT_priest_sf.bbmodel', 'Codex_v4p_kf.bbmodel', 'DeepSeek_v3p_rf.bbmodel']) {
    const actual = blockBody(await (await fetch('./codex_sf/' + file)).json(), file);
    const positions = actual.rest.map(r => r.b.position.toArray());
    const rotations = actual.rest.map(r => r.b.quaternion.toArray());
    for (let frame = 0; frame < 90; frame++) measureSoftParts(actual.person, { metersPerUnit: m });
    assert(JSON.stringify(positions) === JSON.stringify(actual.rest.map(r => r.b.position.toArray())), 'diagnostics retain all attachments on every body');
    assert(JSON.stringify(rotations) === JSON.stringify(actual.rest.map(r => r.b.quaternion.toArray())), 'diagnostics never replace standing tails or hair');
    const tail = actual.rest.find(r => /_Tail_\d+$/.test(r.b.name));
    if (tail) {
      tail.b.rotateX(Math.PI / 4); const authored = tail.b.quaternion.clone();
      const report = measureSoftParts(actual.person, { metersPerUnit: m });
      assert(tail.b.quaternion.equals(authored) && report.maxTurnDegrees > 40, 'report authored tail motion without limiting or overwriting it');
    }
  }
  return { ok: true, checks };
}
