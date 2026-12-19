// First-person input and picking. Layout and collision footprints stay in the map.
import * as THREE from 'three';
import { makeBubbles } from './yard_bubble.js';
import { seatAction } from './seat_motion_check.js';
import { lieSeats, stepClear, LAST_STEP_M } from './yard_bed.js';

// A seat is any Object3D in C.seats (array, or function returning one): its world position is where one stands to sit,
// userData.face the body yaw when seated (else its own world yaw), userData.sit the hip point in its frame,
// userData.boxes its solid parts, userData.foot an optional floor footprint, userData.by whoever holds it.
const seatFace = s => s.userData.face ?? new THREE.Euler().setFromQuaternion(s.getWorldQuaternion(new THREE.Quaternion()), 'YXZ').y;
const seatPoint = s => s.userData.sit ? s.localToWorld(s.userData.sit.clone()) : s.getWorldPosition(new THREE.Vector3());
const turnTo = (a, b) => Math.atan2(Math.sin(b - a), Math.cos(b - a));
const smoothK = k => { k = Math.max(0, Math.min(1, k)); return k * k * (3 - 2 * k); };
const lieCenter = node => { const [x0, z0, x1, z1] = node.userData.rect;
  return node.userData.prop.localToWorld(new THREE.Vector3((x0 + x1) / 2, node.position.y, (z0 + z1) / 2)); };

// One look for every hint in the yard (input, camera, carried furniture): same type, size, backing and fade.
// A hint is shown by adding .show; it fades in and out over the same quarter second.
export const TIP_CSS = `
.yard-tip{box-sizing:border-box;padding:5px 12px;border-radius:6px;background:#0b1511a6;color:#fff;font:14px/22px "Microsoft YaHei",sans-serif;
  letter-spacing:.5px;text-shadow:0 1px 2px #000a;white-space:nowrap;opacity:0;transition:opacity .25s ease;pointer-events:none}
.yard-tip.show{opacity:1}
.yard-tip kbd{display:inline-block;min-width:14px;margin-right:6px;padding:0 4px;border:1px solid #ffffff8c;border-radius:4px;
  background:#ffffff1f;font:12px/18px Consolas,"Microsoft YaHei",monospace;text-align:center}
.yard-tip kbd:not(:first-child){margin-left:14px}
.yard-toast,.yard-intro{position:fixed;left:50%;transform:translateX(-50%)}
.yard-toast{bottom:84px}
.yard-intro{bottom:40px}
.yard-float{position:fixed;transform:translate(0,-50%)}
.yard-menu{position:fixed;display:flex;flex-direction:column;gap:4px;align-items:flex-start}
.yard-menu:empty{display:none}
.yard-menu button{all:unset;box-sizing:border-box;padding:5px 12px;border-radius:6px;background:#0b1511a6;color:#fff;
  font:14px/22px "Microsoft YaHei",sans-serif;letter-spacing:.5px;text-shadow:0 1px 2px #000a;cursor:pointer;pointer-events:auto;
  animation:yard-tip-in .25s ease}
.yard-menu button::before{content:attr(data-key);display:inline-block;min-width:14px;margin-right:8px;padding:0 4px;
  border:1px solid #ffffff8c;border-radius:4px;background:#ffffff1f;font:12px/18px Consolas,"Microsoft YaHei",monospace;text-align:center}
.yard-menu button[data-key=""]::before{visibility:hidden}
.yard-menu button.pick,.yard-menu button:hover{background:#1d3a2fcc;box-shadow:inset 2px 0 0 #ffd76a}
.yard-talk{position:fixed;left:50%;bottom:120px;transform:translateX(-50%);width:min(520px,80vw);pointer-events:auto;animation:yard-tip-in .25s ease}
.yard-talk span{display:block;margin:0 0 4px 2px;color:#fff;font:13px "Microsoft YaHei",sans-serif;text-shadow:0 1px 2px #000a}
.yard-talk input{box-sizing:border-box;width:100%;padding:7px 12px;border:1px solid #ffffff40;border-radius:6px;outline:0;
  background:#0b1511cc;color:#fff;font:15px "Microsoft YaHei",sans-serif}
.yard-talk .yard-invite{margin:6px 0 0 2px;color:#fff;font:13px "Microsoft YaHei",sans-serif;text-shadow:0 1px 2px #000a}
.yard-talk .yard-invite input{width:auto;margin:0 4px 0 0;padding:0;vertical-align:-2px}
.yard-talk .yard-invite label{margin-right:12px;cursor:pointer}
.yard-offscreen{position:fixed!important;left:-9999px;width:1px;height:1px;overflow:hidden}
@keyframes yard-tip-in{from{opacity:0}to{opacity:1}}
`;

function isHair(bone) {
  for (let b = bone; b && b.name !== 'Head'; b = b.parent) if (/hair/i.test(b.name)) return true;
  return false;
}

// Use the original owner of the hit triangle, before cloth seam weights were blended.
export function bodyPart(hit) {
  const mesh = hit.object, a = hit.face?.a, owner = mesh.userData.owner;
  if (a === undefined || !owner || !mesh.skeleton) return null;
  const b = mesh.skeleton.bones[owner[a]];
  // Hair on the scalp counts; hanging back/side hair and clothes remain inert.
  const y = mesh.geometry.attributes.position.getY(a);
  if (b.name === 'Head' || (isHair(b) && y >= 43.5)) return 'head';
  if (/^(Left|Right)Hand/.test(b.name)) return 'hand';
  if (/^(UpBody|ubody|UpperBody)$/.test(b.name) || /_(Waist|Sash)$/.test(b.name)) return y < 30 ? 'waist' : null;
  if (b.name === 'Oface') {
    const pos = mesh.geometry.attributes.position;
    let y = pos.getY(a);
    if (hit.point) {
      const v = [a, hit.face.b, hit.face.c].map(i => mesh.getVertexPosition(i, new THREE.Vector3()));
      const w = THREE.Triangle.getBarycoord(mesh.worldToLocal(hit.point.clone()), ...v, new THREE.Vector3());
      y = w.x * pos.getY(a) + w.y * pos.getY(hit.face.b) + w.z * pos.getY(hit.face.c);
    }
    return y >= 43.5 ? 'head' : 'face';
  }
  if (/^(Face|Eyes|Eyelid|Leswi_Mouth.*|Leswi_Blush)$|Eyelid|Pupil|Eyebrow/.test(b.name)) return 'face';
  return null;
}

// Run in the console: (await import('./yard_input.js')).checkBodyParts(__people)
export function checkBodyParts(people) {
  return people.map((p, i) => {
    const parts = new Set(), mesh = p.mesh;
    for (let a = 0; a < mesh.userData.owner.length; a++) {
      const part = bodyPart({ object: mesh, face: { a } }), name = mesh.skeleton.bones[mesh.userData.owner[a]].name;
      if (/Skirt|Robe|Cape|Train/i.test(name) && part !== null) throw new Error(`Person ${i + 1}: ${name} must be ignored`);
      parts.add(part);
    }
    for (const part of ['face', 'head', 'hand', 'waist']) if (!parts.has(part)) throw new Error(`Person ${i + 1}: missing ${part}`);
    if (!parts.has(null)) throw new Error(`Person ${i + 1}: unrelated parts must be ignored`);
    return { person: i + 1, parts: [...parts] };
  });
}

// The own head and hair in first person: every triangle carried by the Head bone or a bone under it (hair, horns, ears
// hang there on every body) moves to the end of its mesh's index once, so a draw range can stop before them. Undrawn,
// not scaled: a head squeezed to a point sits in the chest, and the soft-part push throws its hair back out as a ball.
// The range is only cut while the own lens draws (see makeYardInput); every other lens, shadows and rays keep the head.
// Works from the bone tree and skin data, so any imported body with a Head bone works too.
export function headlessRanges(body) {
  const roots = [body.byName.Head, body.vrm?.humanoid?.getRawBoneNode?.('head')].filter(Boolean), out = [];
  const under = b => { for (let o = b; o; o = o.parent) if (roots.includes(o)) return true; return false; };
  body.wrap.traverse(mesh => {
    const geo = mesh.geometry, ix = geo?.index;
    if (!mesh.isSkinnedMesh || !ix) return;
    const head = mesh.skeleton.bones.map(under), owner = mesh.userData.owner, si = geo.attributes.skinIndex, sw = geo.attributes.skinWeight;
    // (blocks keep the bone they were made on; elsewhere the bone with the largest weight)
    const onHead = v => {
      if (owner) return head[owner[v]];
      let k = 0; for (let j = 1; j < 4; j++) if (sw.getComponent(v, j) > sw.getComponent(v, k)) k = j;
      return head[si.getComponent(v, k)];
    };
    const keep = [], drop = [];
    for (let t = 0; t < ix.count; t += 3) {
      const tri = [ix.getX(t), ix.getX(t + 1), ix.getX(t + 2)];
      (tri.filter(onHead).length >= 2 ? drop : keep).push(...tri);
    }
    if (!drop.length) return;
    ix.array.set(keep.concat(drop)); ix.needsUpdate = true;
    out.push({ mesh, geo, keep: keep.length });
  });
  return out;
}

// The eye in the Head bone's own space. Eyes sit on the front of the face, not in the middle of the head: on these big
// heads the middle is right above the neck, which then fills the view looking down. Found from an imported body's eye
// bones, or the parts under the head named for the eyes (brows and lashes aside); else the middle of the head.
export function eyeLocal(body, fallback) {
  const H = body.byName.Head, hb = n => body.vrm?.humanoid?.getNormalizedBoneNode?.(n);
  if (hb('leftEye') && hb('rightEye')) {
    H.updateWorldMatrix(true, false);
    return hb('leftEye').getWorldPosition(new THREE.Vector3()).add(hb('rightEye').getWorldPosition(new THREE.Vector3())).multiplyScalar(0.5)
      .applyMatrix4(H.matrixWorld.clone().invert());
  }
  const mesh = body.mesh, owner = mesh.userData?.owner, pos = mesh.geometry?.attributes?.position, bones = mesh.skeleton?.bones || [];
  const at = bones.indexOf(H), eyes = new Set();
  H.traverse(o => { if (/eye/i.test(o.name) && !/brow|lash/i.test(o.name)) eyes.add(o); });
  if (!owner || !pos || at < 0 || !eyes.size) return fallback;
  const sum = new THREE.Vector3(); let n = 0;
  for (let v = 0; v < pos.count; v++) if (eyes.has(bones[owner[v]])) { sum.x += pos.getX(v); sum.y += pos.getY(v); sum.z += pos.getZ(v); n++; }
  // (the geometry is in the bind pose, so the Head's bind inverse takes it into the Head's space)
  return n ? sum.divideScalar(n).applyMatrix4(mesh.skeleton.boneInverses[at]) : fallback;
}

export function makeYardInput(scene, camera, controls, canvas, C) {
  const m = C.W?.metersPerUnit || 1.6 / 46.96566, body = C.avatar, player = body.manual.pos;
  const eye = 1.46 / m, radius = 0.2 / m, keys = new Set(), ray = new THREE.Raycaster();
  let active = false, yaw = 0, pitch = 0, saved, attention = null, wasCarrying = false, selfAction = false;
  let menuItems = null, menuPick = 0, talk = null, seat = null, headHidden = false, lostLock = 0, selfUnlock = false;
  const replies = [];
  const memberName = i => C.people[i].member;
  const nameOf = i => `${C.people[i].name || C.people[i].id} · ${i + 1}`;
  // Slot is only a page position; the member address comes from the software's roster.
  const memberOf = i => ({ slot: i + 1, member: memberName(i) });
  // (11-14, user) What one does to her goes to the page (dyn.html sends it to her, once per thing, never per frame):
  // yard:touched (head, face, hand, carry, back), yard:released (hand, carry, back), yard:approached (she turned round).
  const told = (type, A, what = '') => { if (memberName(A.i)) dispatchEvent(new CustomEvent('yard:' + type, { detail: { member: memberName(A.i), what } })); };
  const carrying = () => !!C.built?.props?.moving || !!C.built?.props?.busy;
  const seats = () => (typeof C.seats === 'function' ? C.seats() : C.seats) || [];
  const lies = () => (typeof C.lies === 'function' ? C.lies() : C.lies) || [];
  // (11-14, user: nothing stays on the screen; a hint shows only when it is needed, all hints alike, as a game's are)
  // The old buttons and the motion list stay in the page, off the screen: the keys below drive them.
  if (!document.getElementById('yard-tip-style')) {
    const css = document.createElement('style'); css.id = 'yard-tip-style'; css.textContent = TIP_CSS; document.head.append(css);
  }
  const hud = document.createElement('div'); hud.id = 'yard-input';
  hud.style.cssText = 'position:fixed;inset:0;z-index:10;pointer-events:none';
  hud.innerHTML = '<div class="yard-offscreen"><button data-mode tabindex="-1">第一人称</button>' +
    '<div data-self hidden><select data-self-motion aria-label="我的动作" tabindex="-1"></select><button data-self-play tabindex="-1">做动作</button><button data-self-stop tabindex="-1">停下动作</button></div></div>' +
    '<div data-status role="status" class="yard-tip yard-toast"></div><div data-intro class="yard-tip yard-intro"></div>' +
    '<div data-ehint class="yard-tip yard-float"><kbd>E</kbd>互动</div><div data-menu class="yard-menu"></div>' +
    '<form data-talk hidden class="yard-talk"><label><span data-talk-label></span><input data-say maxlength="200" autocomplete="off" placeholder="回车发送 · Esc 收起"></label>' +
    '<div class="yard-invite"><label><input type="checkbox" data-invite>当作邀请（各自决定来不来）</label><div data-invite-who hidden></div></div></form>';
  document.body.append(hud);
  const mode = hud.querySelector('[data-mode]'), status = hud.querySelector('[data-status]'), menu = hud.querySelector('[data-menu]');
  const intro = hud.querySelector('[data-intro]'), eHint = hud.querySelector('[data-ehint]');
  const talkBox = hud.querySelector('[data-talk]'), field = hud.querySelector('[data-say]');
  // (11-14, user) Ticked, what is said is an invitation: to whom is ticked below (everyone at first, or the one spoken to);
  // the words are what and where, as written. Each one decides herself whether and when to come (homegather.py).
  const inviteBox = hud.querySelector('[data-invite]'), inviteWho = hud.querySelector('[data-invite-who]');
  inviteBox.onchange = () => { inviteWho.hidden = !inviteBox.checked; field.focus(); };
  const invitees = () => [...inviteWho.querySelectorAll('input:checked')].map(b => b.value);
  const selfControls = hud.querySelector('[data-self]'), selfMotion = hud.querySelector('[data-self-motion]');
  // Reuse the library's public solo gestures; seats, props and paired actions have their own controls.
  for (const name of C.GROUPS.动作.filter(([, , folded]) => !folded).flatMap(([, names]) => names)) {
    const motion = C.MOTIONS[name];
    if (!motion || motion.chair || motion.sofa || motion.fetch || motion.book || motion.skirtFree) continue;
    const option = document.createElement('option'); option.value = option.textContent = name; selfMotion.append(option);
  }
  selfMotion.value = '挥手';
  const bubbles = makeBubbles(camera, canvas);
  const headless = headlessRanges(body), eyeAt = eyeLocal(body, new THREE.Vector3(0, eye, 0).applyMatrix4(body.rig.restInv.Head));
  // Only this lens leaves the own head out; a member looking through their own eyes still sees it (user: else they would
  // see someone without a head). Shadows go through onBeforeShadow, so the head keeps its shadow too.
  // A last guard, whatever the body (user): any of the own body within about 12 cm of the eye is left out too, by a plane
  // just ahead of the eye on the own body's materials. Like the head range it holds only while the own lens draws; for any
  // other lens the plane is moved out of the way. Shadows ignore clipping planes unless asked (clipShadows), rays too.
  const NEAR = 0.12 / m, nearPlane = new THREE.Plane(new THREE.Vector3(0, 0, -1), 1e9), lensDir = new THREE.Vector3();
  const ranges = new Map(headless.map(h => [h.mesh, h.keep]));
  const closeHeads = new Set();
  function clearPartnerHead(q) {
    if (closeHeads.has(q)) return;
    closeHeads.add(q);
    for (const { mesh, geo, keep } of headlessRanges(q)) {
      const before = mesh.onBeforeRender, after = mesh.onAfterRender;
      let previous;
      mesh.onBeforeRender = function(r, s, cam, ...args) {
        before.call(this, r, s, cam, ...args);
        if (active && cam === camera && body.inter?.kind === 'back' && body.inter.other === q &&
            body.inter.phase === 'together' && q.byName.Head.getWorldPosition(new THREE.Vector3()).distanceTo(camera.position) * m < 0.6) {
          previous = { ...geo.drawRange }; geo.setDrawRange(0, keep);
        }
      };
      mesh.onAfterRender = function(...args) {
        if (previous) { geo.setDrawRange(previous.start, previous.count); previous = null; }
        after.apply(this, args);
      };
    }
  }
  body.wrap.traverse(o => {
    if (!o.isMesh) return;
    for (const mat of [].concat(o.material)) { mat.clippingPlanes = [nearPlane]; mat.needsUpdate = true; }
    o.onBeforeRender = (r, s, cam, geo) => {
      if (!headHidden || cam !== camera) return;
      if (ranges.has(o)) geo.setDrawRange(0, ranges.get(o));
      cam.getWorldDirection(lensDir); nearPlane.set(lensDir, -lensDir.dot(cam.position) - NEAR);
    };
    o.onAfterRender = (r, s, cam, geo) => { if (ranges.has(o)) geo.setDrawRange(0, Infinity); nearPlane.constant = 1e9; };
  });
  // The look turns the body's own head, and the lens rides on that head's eyes (user: turning only the lens left the head
  // behind, and looking back one saw into one's own neck; the eyes are ahead of the neck, so turned with the head the neck
  // stays behind them). About 80° either way, and not all the way up or down, from where the motion holds the head. Seated
  // or lying the look stops there; standing or walking, turning further brings the body round with it.
  // Down is also held against the chest, as a chin stops on it: lying, the motion already tips the head forward, and a
  // further 69° put the eye 3 cm over the chest, inside the chest's blocks.
  // Lying, the back of the head rests on the pillow or backrest, so the look tips at most LIE_BACK past straight up toward
  // the head end (user: lying in bed one could tip the head back and look at the headboard).
  const NECK_SIDE = 80 * Math.PI / 180, NECK_UP = 1.2, NECK_DOWN = 1.2, CHIN = 0.8, CHIN_SIDE = 0.5, LIE_BACK = 10 * Math.PI / 180;
  // (from a bone's own frame to a lens looking the way the body faces, upright, at rest)
  const ahead = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), body.rig.facing.z < 0 ? 0 : Math.PI);
  const lensOff = body.rig.rest.Head.mq.clone().invert().multiply(ahead);
  const chestName = ['UpperBody', 'UpBody'].find(n => body.rig.b[n] && body.rig.rest[n]);
  const chestOff = chestName && body.rig.rest[chestName].mq.clone().invert().multiply(ahead);
  const lensOffInv = lensOff.clone().invert(), neck = { side: 0, up: 0, turn: new THREE.Quaternion(), set: null };
  // Runs once the motion has posed the body for this frame, before the hair springs follow the head.
  function turnHead() {
    const H = body.byName.Head;
    if (neck.position) {
      if (H.position.equals(neck.position.set)) { H.position.copy(neck.position.original); H.updateMatrixWorld(true); }
      neck.position = null;
    }
    // (asked twice in one frame: take the first turn back off)
    if (neck.set && H.quaternion.equals(neck.set)) { H.quaternion.multiply(neck.turn.invert()); H.updateMatrixWorld(true); }
    const lastSide = neck.side; neck.set = null; neck.side = neck.up = 0;
    if (!active) return;
    // Follow an automatic approach turn with the head, while keeping the user's own look offset.
    if (attention?.pair && !body.inter?.travel) {
      yaw += turnTo(attention.bodyYaw, body.wrap.rotation.y); attention.bodyYaw = body.wrap.rotation.y;
    }
    // The user's look owns the eyes; body sway must not roll or translate the
    // lens. Seated/lying views retain their completed authored posture.
    let anchor;
    if (!body.inter && !selfAction) {
      if (!seat) anchor = body.rig.rest.Head;
      else {
        const act = body.rig.layers.act;
        if (seat.viewed && seat.phase === 'sit' && act && !act.ending && C.qt(body) - act.t0 >= act.m.len) {
          anchor = seat.headAnchor ||= {
            mp: body.wrap.worldToLocal(H.getWorldPosition(new THREE.Vector3())),
            mq: body.wrap.getWorldQuaternion(new THREE.Quaternion()).invert().multiply(H.getWorldQuaternion(new THREE.Quaternion())),
          };
        }
      }
    }
    if (anchor) {
      neck.position = { original: H.position.clone(), set: new THREE.Vector3() };
      const at = body.wrap.localToWorld(anchor.mp.clone());
      H.position.copy(H.parent.worldToLocal(at));
      neck.position.set.copy(H.position);
      const upright = body.wrap.getWorldQuaternion(new THREE.Quaternion()).multiply(anchor.mq);
      H.quaternion.copy(H.parent.getWorldQuaternion(new THREE.Quaternion()).invert().multiply(upright));
    }
    H.updateWorldMatrix(true, false);
    const lens = H.getWorldQuaternion(new THREE.Quaternion()).multiply(lensOff);
    const want = new THREE.Vector3(0, 0, -1).applyEuler(new THREE.Euler(pitch, yaw, 0, 'YXZ')).applyQuaternion(lens.clone().invert());
    const lift = Math.asin(THREE.MathUtils.clamp(want.y, -1, 1));
    let up = THREE.MathUtils.clamp(lift, -NECK_DOWN, NECK_UP);
    // (asked past the top or bottom -- lying back, straight down is behind the head -- the side stays put rather than
    // flipping round to the far side; straight up or down, where which way is sideways is lost, it keeps the side it had)
    let side = up === lift ? Math.atan2(-want.x, -want.z) : Math.hypot(want.x, want.z) < 0.2 ? lastSide : Math.atan2(-want.x, Math.abs(want.z));
    const over = Math.abs(side) > NECK_SIDE ? side - Math.sign(side) * NECK_SIDE : 0; side -= over;
    const t = new THREE.Quaternion().setFromEuler(new THREE.Euler(up, side, 0, 'YXZ'));
    if (chestOff) {
      const chest = body.rig.b[chestName].getWorldQuaternion(new THREE.Quaternion()).multiply(chestOff).invert();
      // (turned to one side the chin comes down on the shoulder sooner: looking back over it at 48° down, the eye was 7 cm
      // above the shoulder)
      // (lying, the limit narrows only half as much as the head turns: the full narrowing slanted the limit so much that
      //  turning pushed the look back and dragging toward it slid it round -- the "ball" in front of the chest, 11-08;
      //  not narrowing at all let the eye come within 6 cm of the shoulder)
      const chinAt = s => CHIN * (1 - (seat?.lie ? CHIN_SIDE / 2 : CHIN_SIDE) * Math.abs(Math.sin(s)));
      for (let k = 0; k < (seat?.lie ? 3 : 2); k++) {
        const look = new THREE.Vector3(0, 0, -1).applyQuaternion(lens.clone().multiply(t));
        const low = Math.asin(THREE.MathUtils.clamp(look.clone().applyQuaternion(chest).y, -1, 1)) + chinAt(side);
        if (low >= 0) break;
        // (lying, a drag's small push past the limit goes back onto its nearest point -- turned straight away from the
        //  chest, about the axis across the look and the chest's own up -- not by the head's nod alone, which is slanted
        //  to the limit and slid the look round the chest as if over a ball: 11-08, user "像是胸前有一个透明的球形碰撞箱".
        //  A look asked far past it -- straight down into the bed -- still only nods, so the head is not swung aside.)
        if (!seat?.lie || low < -0.15) { up = Math.min(NECK_UP, up - low); t.setFromEuler(new THREE.Euler(up, side, 0, 'YXZ')); continue; }
        const chestUp = new THREE.Vector3(0, 1, 0).applyQuaternion(chest.clone().invert());
        const axis = new THREE.Vector3().crossVectors(look, chestUp);
        if (axis.lengthSq() < 1e-8) break;
        look.applyAxisAngle(axis.normalize(), -low);
        const w = look.applyQuaternion(lens.clone().invert());
        up = THREE.MathUtils.clamp(Math.asin(THREE.MathUtils.clamp(w.y, -1, 1)), -NECK_DOWN, NECK_UP);
        side = THREE.MathUtils.clamp(Math.atan2(-w.x, -w.z), -NECK_SIDE, NECK_SIDE);
        t.setFromEuler(new THREE.Euler(up, side, 0, 'YXZ'));
      }
    }
    if (seat?.lie) {
      // (lying on one's back the head's own up points to the head end, so a lower nod takes the look off it)
      const toHead = body.rig.facing.clone().applyAxisAngle(new THREE.Vector3(0, 1, 0), body.wrap.rotation.y).setY(0).normalize().negate();
      for (let k = 0; k < 2; k++) {
        const back = Math.asin(THREE.MathUtils.clamp(new THREE.Vector3(0, 0, -1).applyQuaternion(lens.clone().multiply(t)).dot(toHead), -1, 1)) - LIE_BACK;
        if (back <= 0) break;
        up = Math.max(-NECK_DOWN, up - back); t.setFromEuler(new THREE.Euler(up, side, 0, 'YXZ'));
      }
    }
    neck.turn.copy(lensOff).multiply(t).multiply(lensOffInv);
    H.quaternion.multiply(neck.turn); H.updateMatrixWorld(true);
    Object.assign(neck, { set: H.quaternion.clone(), side, up });
    // Past the limit: a free standing body turns for the next frame and the look keeps what was asked; otherwise the look
    // is held where the head could reach.
    const free = !seat && !attention && !body.nav && !body.inter, f = new THREE.Vector3(0, 0, -1).applyQuaternion(lens.multiply(t));
    if (over && free) { body.manual.yaw = body.wrap.rotation.y + over; return; }
    if (over && body.inter?.travel && !attention?.ending) { attention.turn = body.wrap.rotation.y + over; return; }
    // (lying, straight up is the middle of the look, so it is not held off the room's upright)
    const top = seat?.lie ? Math.PI / 2 : 1.45;
    yaw = Math.atan2(-f.x, -f.z); pitch = THREE.MathUtils.clamp(Math.asin(THREE.MathUtils.clamp(f.y, -1, 1)), -top, top);
  }
  const headPoint = q => {
    const point = new THREE.Vector3();
    return () => { q.byName.Head.getWorldPosition(point); point.y += 14; return point; };
  };
  const tag = document.createElement('div'); tag.id = 'yard-person-name'; tag.hidden = true; tag.className = 'yard-tip show';
  tag.style.cssText = 'position:fixed;transform:translate(-50%,-100%);z-index:8';
  document.body.append(tag);
  // (first person: only a small dot where E and clicks aim)
  const cross = document.createElement('div'); cross.id = 'yard-crosshair';
  cross.style.cssText = 'position:fixed;left:50%;top:50%;width:4px;height:4px;margin:-2px 0 0 -2px;border-radius:50%;background:#ffffffb3;box-shadow:0 0 2px #000a;pointer-events:none;z-index:8;display:none'; document.body.append(cross);
  // A line about what just happened: shown, then faded after a few seconds. The text stays for whoever reads it later.
  let toastTimer = 0;
  const say = text => {
    status.textContent = text; status.classList.toggle('show', !!text); clearTimeout(toastTimer);
    toastTimer = setTimeout(() => status.classList.remove('show'), 3200);
  };
  // Shown once, a while after the yard opens (and once on first entering first person); then faded.
  let introShown = false, firstPersonShown = false;
  function showIntro(html, ms = 6000) {
    intro.innerHTML = html; intro.classList.add('show');
    setTimeout(() => intro.classList.remove('show'), ms);
  }
  function stopSelf() {
    if (!selfAction) return;
    C.stop(body.rig, C.qt(body)); C.stopUp(body.rig, C.qt(body)); selfAction = false;
  }
  function playSelf() {
    if (!active || carrying() || seat || attention || body.inter || body.nav || menuItems || talk) { say('请先结束当前互动或起身，再做自己的动作'); return; }
    keys.clear(); stopSelf(); body.manual.yaw = yaw;
    selfAction = C.play(body.rig, selfMotion.value, C.MOTIONS, C.qt(body));
    say(`你正在${selfMotion.value}（Esc 或「停下动作」结束）`);
  }
  hud.querySelector('[data-self-play]').onclick = playSelf;
  hud.querySelector('[data-self-stop]').onclick = () => { if (selfAction) { stopSelf(); say('已停下自己的动作'); } };
  // The camera (set by the page): while it counts down or shows the picture, nothing else opens.
  const photoOn = () => !!api.photo?.phase;
  let menuBack = null, menuAside = false;
  const closeMenu = () => { menuItems = null; menuBack = null; menu.replaceChildren(); };
  // A choice menu works three ways: number keys, arrows plus E/Enter, or a mouse click. It opens beside the member it is
  // about (else just right of the middle); the pointer is let go so it can be clicked, and walking stops. back: where Esc
  // returns to (a list of motions goes back to the kinds).
  function openMenu(items, { back = null } = {}) {
    menuItems = items; menuPick = 0; menuBack = back; menu.replaceChildren(); menuAside = !!attention;
    items.forEach((it, k) => { const b = document.createElement('button'); b.type = 'button'; b.textContent = it.label; b.dataset.key = k < 9 ? k + 1 : ''; b.onclick = () => choose(k); menu.append(b); });
    markMenu(); keys.clear(); placeMenu();
    if (active && document.pointerLockElement === canvas) { selfUnlock = true; document.exitPointerLock(); }
  }
  function markMenu() { [...menu.children].forEach((b, k) => b.classList.toggle('pick', k === menuPick)); }
  function choose(k) { const it = menuItems?.[k]; if (!it) return; closeMenu(); it.run(); }
  // While holding someone: only a quiet "Esc 放开" low in the middle (also clickable).
  // The hands have met (the pair is together, or she is being lifted or held): told once, then and not before.
  // A pat on the head or face is together while the arm is still on its way: told only once the hand is there.
  function contact(A) {
    if (A.touched || !['together', 'lift', 'carry'].includes(body.inter?.phase)) return;
    if ((A.pair === 'head' || A.pair === 'face') && !handThere(A.pair)) return;
    A.touched = true; told('touched', A, A.pair);
  }
  // The reaching hand of 摸头 / 摸脸 is all the way there (右手到程度 has come to 1).
  function handThere(kind) {
    const U = body.rig.layers.up, name = kind === 'head' ? '摸头' : '摸脸';
    if (!U || U.ending || U.name !== name) return false;
    const full = U.m.keys.find(k => (k.右手到程度 ?? 0) >= 1);
    return !!full && C.qt(body) - U.t0 >= full.t;
  }
  function releaseLine() {
    menu.replaceChildren(); const b = document.createElement('button'); b.type = 'button'; b.textContent = '放开'; b.dataset.key = 'Esc'; b.onclick = dismiss;
    menu.append(b); menuAside = false; placeMenu(true);
  }
  function placeMenu(low = false) {
    if (!menu.childElementCount) return;
    if (low) { Object.assign(menu.style, { left: '50%', top: '', bottom: '40px', transform: 'translateX(-50%)' }); return; }
    Object.assign(menu.style, { left: 'calc(50% + 48px)', top: '50%', bottom: '', transform: 'translateY(-50%)' });
  }
  function personMenu(A) {
    openMenu([['对话', () => startTalk(A)], ['摸头', () => begin(A, 'head')], ['摸脸', () => begin(A, 'face')], ['牵手', () => begin(A, 'hand')],
      ['抱起', () => begin(A, 'carry')], ['从后面搂住', () => begin(A, 'back')]].map(([label, run]) => ({ label, run })));
  }
  // R: the kinds of one's own motions, then the motions of a kind.
  function selfMenu() {
    const have = new Set([...selfMotion.options].map(o => o.value));
    const kinds = C.GROUPS.动作.filter(([, , folded]) => !folded).map(([kind, names]) => [kind, names.filter(n => have.has(n))]).filter(([, names]) => names.length);
    openMenu(kinds.map(([kind, names]) => ({ label: kind, run: () => openMenu(names.map(name => ({ label: name, run: () => { selfMotion.value = name; playSelf(); } })), { back: selfMenu }) })));
  }
  // Menus the page adds on a key (M: time of day and music); each returns its items when opened.
  const menuKeys = {};
  // Whether a new layer (box, menu, own motion) may open now.
  const canOpen = () => !carrying() && !photoOn() && !talk && !menuItems;
  function openTalk(A = null) {
    talk = { A }; composing = false; talkBox.hidden = false; field.value = ''; field.readOnly = false; keys.clear(); lostLock = 0;
    document.body.classList.remove('yard-ui-hidden');
    const label = A ? `对 ${nameOf(A.i)} 说` : '对大家说';
    hud.querySelector('[data-talk-label]').textContent = label;
    field.setAttribute('aria-label', label);
    inviteBox.checked = false; inviteWho.hidden = true; inviteWho.textContent = '';
    for (const [i, q] of C.people.entries()) {
      if (!q.member) continue;
      const box = document.createElement('label'), tick = document.createElement('input');
      tick.type = 'checkbox'; tick.value = q.member; tick.checked = !A || A.i === i;
      box.append(tick, q.name || q.member); inviteWho.append(box);
    }
    if (document.pointerLockElement === canvas) { selfUnlock = true; document.exitPointerLock(); }
    field.focus();
  }
  function startTalk(A) { if (attention === A) openTalk(A); }
  function broadcastTalk() {
    if (talk && !talk.A) { field.focus(); return; }
    if (!canOpen()) return;
    openTalk();
  }
  function closeTalk() { talk = null; composing = false; talkBox.hidden = true; field.readOnly = false; field.blur(); }
  let composing = false;
  field.addEventListener('compositionstart', () => { composing = true; });
  field.addEventListener('compositionend', () => { composing = false; });
  // Sent: the box closes (and a member's options with it). Not sent: the words stay, to try again. Only the answer to
  // this box's own sending is acted on; a box opened since is left alone.
  talkBox.onsubmit = async ev => {
    ev.preventDefault();
    const text = field.value.trim(), session = talk;
    if (!text || !session || session.sending || composing || ev.isComposing) return;
    let sent, to = null;
    const inviting = inviteBox.checked ? invitees() : null;
    if (inviting && !inviting.length) { say('请勾选要邀请的人'); return; }
    if (inviting) sent = window.__yardHappened?.tell({ kind: 'invite', text, members: inviting });
    else if (!session.A) sent = window.__yardHappened?.tell({ kind: 'say', text });   // (no target, no pretend reply)
    else {
      to = memberOf(session.A.i);
      const out = new CustomEvent('yard:say', { detail: { to, text, sent: undefined }, cancelable: true });
      // A listener that will answer calls preventDefault() and may give detail.sent (whether Leswi took it); otherwise a
      // placeholder reply proves the round trip.
      const answered = !dispatchEvent(out) || api.onSay?.(to, text) === true;
      sent = out.detail.sent === undefined ? true : out.detail.sent;
      if (!answered) replies.push({ to, text: '（测试回复）', left: 0.6 });
    }
    if (sent?.then) {
      session.sending = true; field.readOnly = true;
      try { sent = await sent; } catch { sent = false; }
      session.sending = false;
    }
    if (talk !== session) return;
    field.readOnly = false;
    if (!sent) { say('没能发出去，文字已保留；请稍后重试'); return; }
    field.value = '';
    const named = m => C.people.find(q => q.member === m)?.name || m;
    say(inviting ? `你邀请了 ${inviting.map(named).join('、')}：${text}（来不来由她们自己定）`
      : session.A ? `你对 ${nameOf(session.A.i)} 说：${text}` : `你对大家说：${text}`);
    closeTalk();
    if (session.A && attention === session.A) {
      session.A.sent = !inviting;
      dismiss();
    }
  };
  // Incoming line from a member: from = { slot } or { member }; returns whether someone was there to say it.
  function receive(from, text) {
    let i = from?.slot ? from.slot - 1 : -1;
    if (i < 0 && from?.member) i = talk?.A && memberName(talk.A.i) === from.member ? talk.A.i : C.people.findIndex(p => p.member === from.member);
    const q = C.people[i]; if (!q || !text) return false;
    if (q.nav?.listening && attention?.walk !== q.nav) q.nav.listening = C.qt(q) + 1;
    const face = from.expression ? () => { q.exprFor = { e: from.expression, until: C.qt(q) + 2.5 }; } : null;
    bubbles.show(`p${i}`, headPoint(q), String(text), undefined, from.slot ? '' : q.name || q.member, face);
    return true;
  }
  // Esc peels one layer at a time: the camera, input box, menu, seat, then the interaction itself. (Carried furniture
  // is above all of them; yard_props takes that Esc before it gets here.)
  function escapeLayer() {
    if (photoOn()) { api.photo.cancel(); return 'photo'; }   // (the camera says what became of it)
    if (menuItems && menuBack) { menuBack(); return 'menu'; }
    if (talk) {
      closeTalk(); const A = attention;
      if (A?.still) openMenu([{ label: '对话', run: () => startTalk(A) }]); else if (A) personMenu(A);
      return 'talk';
    }
    if (menuItems) { const was = attention; dismiss(); if (was) say('互动结束'); return 'menu'; }
    if (seat) { standUp(); return 'seat'; }
    if (selfAction) { stopSelf(); say('已停下自己的动作'); return 'self'; }
    keys.clear(); dismiss(); say('互动结束');
    if (document.pointerLockElement === canvas) { selfUnlock = true; document.exitPointerLock(); }
    return 'end';
  }
  function dismiss() {
    closeMenu(); if (talk) closeTalk(); tag.hidden = true;
    if (attention) {
      const A = attention;
      if (A.pair && body.inter) {
        if (!A.ending) {
          contact(A);
          if (C.releasePair(body, C.qt(body)) === false) { A.hold = A.elapsed = 0; return; }
          if (A.touched && A.pair !== 'head' && A.pair !== 'face') told('released', A, A.pair);
        }
        A.ending = true; return;
      }
      if (A.touch) { C.stop(A.q.rig, C.qt(A.q)); camera.fov = A.fov; camera.updateProjectionMatrix(); }
      if (A.pair) {
        player.copy(body.wrap.position); body.manual.yaw = body.wrap.rotation.y;
        if (A.previous) { A.previous.pos.copy(A.q.wrap.position); A.previous.yaw = A.q.wrap.rotation.y; A.previous.walking = false; }
      }
      // A pause belongs to this route only. A replacement or cancellation must never bring it back.
      if (A.walk && A.q.nav === A.walk) A.walk.listening = A.sent ? C.qt(A.q) + 8 : 0;
      if (!A.still) A.q.manual = A.previous;
      attention = null;
    }
  }
  function begin(A, kind) {
    if (attention !== A) return;
    closeMenu();
    if (['hand', 'carry', 'back'].includes(kind) || active) {
      if (!active) { say('请先进入第一人称，用你的替身互动'); dismiss(); return; }
      if (!C.startInter(kind, body, A.q, C.qt(body))) { say('这里没有足够空间，请走到开阔处再试'); dismiss(); return; }
      // (touched is told in the frame the hands meet, not here: walking over, cancelled or refused, she was not touched)
      A.pair = kind; A.elapsed = 0; A.hold = 0; A.bodyYaw = body.wrap.rotation.y; A.touched = false;
      if (kind === 'back') clearPartnerHead(A.q);
      if (!['head', 'face'].includes(kind)) releaseLine();
      say(`正在${{ head: '摸头', face: '摸脸', hand: '牵手', carry: '抱起', back: '从后面搂住' }[kind]}：${nameOf(A.i)}（Esc 结束）`);
      return;
    }
    const name = kind === 'head' ? '被摸头' : '被摸脸';
    A.touch = kind; A.fov = camera.fov; A.until = C.qt(A.q) + C.MOTIONS[name].len + 0.4;
    C.play(A.q.rig, name, C.MOTIONS, C.qt(A.q)); told('touched', A, kind);
    say(`正在${kind === 'head' ? '摸头' : '摸脸'}：${nameOf(A.i)}（Esc 结束）`);
  }
  const canPause = q => q.member && !q.inter && !q.atDesk && q.nav?.pos &&
    (q.nav.phase === 'walk' && q.nav.stand || q.nav.phase === 'walk2' && q.nav.back);
  function selectPerson(i, part, fromClick = false) {
    dismiss(); if (attention) return;
    const q = C.people[i];
    // (11-10, user: sat down she could not be clicked at all) Sat, lain down or held in a pose is not being busy: she
    // can be spoken to where she is, not turned round or stood up -- whether she gets up is hers to choose.
    const held = C.MOTIONS?.[q.rig?.layers?.act?.name], resting = !q.inter && q.member &&
      (q.nav?.phase === 'sit' || (!q.nav && held && (held.hold || held.loop) && !q.rig.layers.act.ending));
    const walk = canPause(q) ? q.nav : null;
    if (resting || walk || (seat && !q.nav && !q.inter && q.member)) {
      stopSelf();
      const A = { q, i, part: 'menu', walk, still: true, ready: true, elapsed: 0 };
      if (walk) walk.listening = Infinity;
      attention = A; tag.textContent = nameOf(i);
      openMenu([{ label: '对话', run: () => startTalk(A) }]);
      keys.clear(); if (fromClick && document.pointerLockElement === canvas) { selfUnlock = true; document.exitPointerLock(); }
      return;
    }
    if (q.nav || q.inter || seat) { say(`${nameOf(i)} 正在忙，请等动作完成`); return; }
    stopSelf();
    const pos = q.wrap.position, viewer = active ? player : camera.position;
    const target = Math.atan2(viewer.x - pos.x, viewer.z - pos.z) - Math.atan2(q.rig.facing.x || 0, q.rig.facing.z);
    attention = { q, i, part, previous: q.manual, from: q.wrap.rotation.y, target, elapsed: 0, ready: false };
    q.manual = { pos: pos.clone(), yaw: q.wrap.rotation.y, walking: false };
    C.stop(q.rig, C.qt(q)); C.stopUp(q.rig, C.qt(q));
    say(`${nameOf(i)} 正在转身`); told('approached', attention);
    // A click picks with the free pointer; E keeps the view locked and uses the keyboard menu.
    keys.clear(); if ((fromClick || part !== 'menu') && document.pointerLockElement === canvas) { selfUnlock = true; document.exitPointerLock(); }
  }
  // What the crosshair is on: a person hit by the centre ray, or a free seat near the view direction.
  function aimed() {
    ray.setFromCamera(new THREE.Vector2(0, 0), camera); ray.layers.mask = camera.layers.mask;
    const hit = ray.intersectObjects(scene.children, true).find(h => { let o = h.object; while (o) { if (!o.visible) return false; o = o.parent; } return true; });
    let best = null;
    if (hit && hit.distance * m <= 2.2) {
      const ancestors = []; for (let o = hit.object; o; o = o.parent) ancestors.push(o);
      const i = C.people.findIndex(q => ancestors.includes(q.wrap));
      if (i >= 0) best = { person: i, distance: hit.distance };
    }
    // The eye moves around the neck when turning. E also accepts the narrow core of the body beside the centre ray.
    if (!best) for (const [i, q] of C.people.entries()) {
      if (!q.wrap.visible) continue;
      const onRay = new THREE.Vector3(), onBody = new THREE.Vector3();
      const gap = ray.ray.distanceSqToSegment(q.byName.Head.getWorldPosition(new THREE.Vector3()), q.byName.AllBody.getWorldPosition(new THREE.Vector3()), onRay, onBody);
      const distance = onRay.distanceTo(camera.position);
      if (gap * m * m <= 0.16 ** 2 && distance * m <= 2.2 && distance > 0 && (!best || distance < best.distance)) best = { person: i, distance };
    }
    // Seats compete by angle (a sofa's seats sit side by side); a person in the ray wins over a seat behind them.
    // One within the last step wins over one farther: standing by a chair the view cannot tilt down onto it, and the
    // crosshair passes over to the chair behind, which E would only answer "come closer" for.
    const look = camera.getWorldDirection(new THREE.Vector3()), person = best;
    const within = w => Math.hypot(w.x - player.x, w.z - player.z) * m <= LAST_STEP_M;
    let rank = Infinity;
    for (const s of seats()) {
      if (s.userData.by && s.userData.by !== body) continue;
      const p = seatPoint(s), d = p.distanceTo(camera.position), a = look.angleTo(p.clone().sub(camera.position));
      const r = a + (within(s.getWorldPosition(new THREE.Vector3())) ? 0 : 1);
      if (Math.hypot(p.x - player.x, p.z - player.z) * m > 2 || a > 0.5 || r > rank || (person && person.distance < d)) continue;
      rank = r; best = { seat: s, distance: d };
    }
    // A lounger is long: aim at its middle, and allow a little more reach than a chair.
    for (const node of lies()) {
      if ((node.userData.by && node.userData.by !== body) || !node.userData.rect || C.built?.props?.moving) continue;
      const p = lieCenter(node), d = p.distanceTo(camera.position), a = look.angleTo(p.clone().sub(camera.position));
      const r = a + (lieSeats(node).some(x => within(x.getWorldPosition(new THREE.Vector3()))) ? 0 : 1);
      if (Math.hypot(p.x - player.x, p.z - player.z) * m > 2.2 || a > 0.5 || r > rank || (person && person.distance < d)) continue;
      rank = r; best = { lie: node, distance: d };
    }
    return best;
  }
  function interact() {
    if (carrying()) return;
    if (seat) { standUp(); return; }
    if (attention || body.inter || photoOn()) return;
    // (whoever "E 互动" floats beside is the one E reaches, even when the narrow aim just misses her)
    let target = aimed();
    if (!target && hinted !== null) target = { person: hinted, distance: C.people[hinted].wrap.position.distanceTo(camera.position) };
    const props = C.built?.props, hit = props?.pick(camera), fixture = hit && props.snapshot().fixtures?.find(f => f.id === (hit.prop.fixtureId || hit.prop.id));
    if (fixture && (!target || hit.distance <= target.distance)) {
      const set = async patch => say(await props.setFixture(fixture.id, patch) ? '设置已保存' : props.status || '设置未能保存，已保持原样');
      if (fixture.kind === 'lamp') openMenu([
        { label: fixture.enabled ? '关灯' : '开灯', run: () => set({ enabled: !fixture.enabled }) },
        { label: '调暗', run: () => set({ brightness: Math.max(0, fixture.brightness - 0.25) }) },
        { label: '调亮', run: () => set({ brightness: Math.min(1, fixture.brightness + 0.25) }) }
      ]);
      else {
        const choices = [{ label: fixture.kind === 'curtain' ? (fixture.open ? '拉上窗帘' : '拉开窗帘') : (fixture.open ? '关门' : '推开门'), run: () => set({ open: !fixture.open }) }];
        if (fixture.kind === 'door') choices.push({ label: '敲门', run: () => {
          window.dispatchEvent(new CustomEvent('yard:knock', { detail: { room: fixture.id.replace(/-(front|back)$/, ''), place: [player.x, player.z] } }));
          say('敲了敲门');
        } });
        openMenu(choices);
      }
      return;
    }
    if (!target) {
      const props = C.built?.props, hit = props?.pick(camera);
      if (hit) { openMenu([{ label: '复原家具布局', run: () => props.reset() }]); say(hit.prop.label + '：F 拿起；E 确认复原，Esc 关闭'); return; }
      say('把准星对准成员或家具，走到 2 米内再按 E；F 拿起家具'); return;
    }
    if (target.seat) sitDown(target.seat); else if (target.lie) lieDown(target.lie); else selectPerson(target.person, 'menu');
  }
  // The slide from where she stands into a seat or onto a bed: no wall, rail, water, floor edge or rise on the way.
  function lastStepClear(to) {
    return stepClear({ W: { metersPerUnit: m }, standAt: (x, z, r) => C.built.standAt(x, z, r) }, player, to, radius);
  }
  function lieDown(node) {
    // The nearest exit. (11-16, user: as a seat, furniture by the bed side does not stop it -- slid past with the
    //  lying down; a wall, water or rail does.) The slide is the last step only: under LAST_STEP_M from where she
    //  stands, and the whole of it walls and rises only (stepClear), as a member's lying down (GPT's review).
    const all = lieSeats(node).map(s => {
      const stand = s.getWorldPosition(new THREE.Vector3()), at = C.built?.standAt?.(stand.x, stand.z, radius);
      return { s, stand, at, rank: stand.distanceToSquared(player) };
    }).filter(c => c.at?.ok || c.at?.why === 'furniture').sort((a, b) => a.rank - b.rank);
    if (!all.length) { say('床边站不下，换个位置'); return; }
    const near = all.filter(c => Math.hypot(c.stand.x - player.x, c.stand.z - player.z) * m <= LAST_STEP_M);
    if (!near.length) { say('离床边再近一点（1 米内）再按 E'); return; }
    const sides = near.filter(c => lastStepClear(c.stand));
    if (!sides.length) { say('到床边这一步被墙或栏杆挡住了，换个位置'); return; }
    const { s, stand, at } = sides[0];
    stopSelf();
    stand.y = at.y; s.userData.by = body; node.userData.by = body; keys.clear();
    seat = { s, lie: node, phase: 'approach', t: 0, from: player.clone(), to: stand, face: seatFace(s), lieFace: seatFace(s.userData.along) };
    say('正在躺下（E 或 Esc 起身）');
  }
  function sitDown(s) {
    const clearance = C.built?.props?.checkSeat?.(body, s, { motions: C.MOTIONS });
    if (clearance && !clearance.ok) { say(clearance.reason); return; }
    const stand = s.getWorldPosition(new THREE.Vector3()), at = C.built?.standAt?.(stand.x, stand.z, radius);
    // A table or tea table in front is fine (the legs go under it); a wall, water or rail is not.
    if (!at?.ok && at?.why !== 'furniture') { say('椅子前面站不下，换个位置'); return; }
    // The slide onto it is the last step, as the bed's: within LAST_STEP_M, walls and rises only along the way.
    if (Math.hypot(stand.x - player.x, stand.z - player.z) * m > LAST_STEP_M) { say('离座位再近一点（1 米内）再按 E'); return; }
    if (!lastStepClear(stand)) { say('到座位这一步被墙或栏杆挡住了，换个位置'); return; }
    stopSelf();
    stand.y = at.y; s.userData.by = body; keys.clear();
    seat = { s, phase: 'approach', t: 0, from: player.clone(), to: stand, face: seatFace(s) };
    say('正在坐下（E 或 Esc 起身）');
  }
  function standUp() {
    const S = seat; if (!S) return;
    if (S.phase === 'approach' || (S.phase === 'sit' && body.nav?.phase === 'turn')) { body.nav = null; endSeat(); return; }
    if (S.phase === 'sit') {
      const clearance = C.built?.props?.checkSeat?.(body, S.s, { face: S.face, motions: C.MOTIONS });
      if (clearance && !clearance.ok) { say(clearance.reason); return; }
      if (S.s.userData.motion) {
        S.to.copy(S.s.getWorldPosition(new THREE.Vector3()));
        if (body.nav) { body.nav.pos.copy(S.to); body.nav.stand.copy(S.to); }
      }
      C.stop(body.rig, C.qt(body)); S.phase = 'up'; say('正在起身');
    }
  }
  function endSeat() {
    const S = seat; seat = null; S.s.userData.by = null; body.chair = null;
    if (S.lie) S.lie.userData.by = null;
    if (S.phase !== 'approach') { player.copy(S.to); body.manual.yaw = S.face; }
    // Got up with the feet under a table: step out to the nearest free spot, or the walk could not leave.
    if (!canStandBase(player.x, player.z)) {
      let out = null;
      for (const c of C.nav?.nodes || []) if (canStand(c.pos.x, c.pos.z) && (!out || c.pos.distanceToSquared(player) < out.distanceToSquared(player))) out = c.pos;
      if (out) player.copy(out);
    }
    say('已起身');
  }
  function toggle() {
    if (carrying()) return;
    if (!C.W) { say('院子加载后才能进入第一人称'); return; }
    if (body.inter) { dismiss(); say('正在结束互动，请稍后切换视角'); return; }
    if (seat) { standUp(); say('正在起身，起身后再切换视角'); return; }
    if (!active && !canStand(player.x, player.z)) {
      let spawn;
      for (const c of C.nav?.nodes || []) if (canStand(c.pos.x, c.pos.z) && (!spawn || c.pos.distanceToSquared(player) < spawn.distanceToSquared(player))) spawn = c.pos;
      if (!spawn) { say('暂时没有可站立的位置'); return; }
      player.copy(spawn);
    }
    if (!active) player.y = C.built.standAt(player.x, player.z, radius).y;
    active = !active; keys.clear(); dismiss(); stopSelf(); selfControls.hidden = !active;
    if (active) {
      saved = { pos: camera.position.clone(), quat: camera.quaternion.clone(), fov: camera.fov, near: camera.near, target: controls.target.clone() };
      const dir = new THREE.Vector3().subVectors(controls.target, camera.position); yaw = Math.atan2(-dir.x, -dir.z); pitch = 0;
      camera.fov = 65; camera.near = NEAR; controls.enabled = false;
      document.getElementById('ui').hidden = true;
      if (!firstPersonShown) { firstPersonShown = true; showIntro('<kbd>WASD</kbd>走路<kbd>右键</kbd>转动视角<kbd>V</kbd>回到全景'); }
    } else {
      if (document.pointerLockElement === canvas) document.exitPointerLock();
      camera.position.copy(saved.pos); camera.quaternion.copy(saved.quat); camera.fov = saved.fov; camera.near = saved.near;
      controls.target.copy(saved.target); controls.enabled = true; controls.update();
      document.getElementById('ui').hidden = false; say('已返回全景');
    }
    camera.updateProjectionMatrix(); mode.textContent = active ? '返回全景' : '第一人称'; cross.style.display = active ? '' : 'none';
    turnHead();
    afterPose();
  }
  mode.onclick = toggle;
  function canStand(x, z) { return canStandBase(x, z) && seatDepth(x, z) === 0; }
  function canStandBase(x, z, r = radius, partner = null, airborne = false) {
    const at = C.built?.standAt?.(x, z, r), edge = airborne && at?.why === 'edge';
    if (!at?.ok && !edge) return false;
    // A carried foot can overhang a stair edge. Check solids too: standAt reports missing floor before walls.
    if (edge && C.FURN.some(f => x > f.min.x - r && x < f.max.x + r && z > f.min.y - r && z < f.max.y + r)) return false;
    // The query owns the map; only furniture placed by the page is checked here.
    if (C.furniture.some(f => x > f.min.x - r && x < f.max.x + r && z > f.min.y - r && z < f.max.y + r)) return false;
    return !C.people.some(q => q !== partner && q.wrap.visible && Math.hypot(x - q.wrap.position.x, z - q.wrap.position.z) < r + 6) &&
      !C.people.some(q => q.chair?.userData.own && q.chair.parent && q.chair.userData.foot &&
        x > q.chair.userData.foot.min.x - r && x < q.chair.userData.foot.max.x + r && z > q.chair.userData.foot.min.y - r && z < q.chair.userData.foot.max.y + r);
  }
  // How far a body at x,z is inside a seat's footprint (0 = clear). Standing up leaves one just inside it, so walking
  // only refuses steps that go deeper.
  function seatDepth(x, z, r = radius) {
    let depth = 0;
    for (const s of seats()) {
      const f = s.userData.foot; if (!f || f.moving) continue;
      const d = Math.min(x - f.min.x + r, f.max.x + r - x, z - f.min.y + r, f.max.y + r - z);
      if (d > depth) depth = d;
    }
    return depth;
  }
  function step(dt) {
    // Cancelling can put the furniture back where the player has walked while carrying it.
    if (wasCarrying && !carrying() && C.built?.standAt(player.x, player.z, radius).why === 'furniture') {
      let out = null;
      for (const c of C.nav?.nodes || []) if (canStand(c.pos.x, c.pos.z) && (!out || c.pos.distanceToSquared(player) < out.distanceToSquared(player))) out = c.pos;
      if (out) player.copy(out);
    }
    wasCarrying = carrying();
    if (selfAction && !body.rig.layers.act && !body.rig.layers.up) { selfAction = false; say('自己的动作已结束'); }
    // Esc that only released the pointer lock (the browser may swallow the key) still counts as one layer.
    if (lostLock && performance.now() - lostLock > 120) { lostLock = 0; escapeLayer(); }
    for (let k = replies.length - 1; k >= 0; k--) if ((replies[k].left -= dt) <= 0) { receive(replies[k].to, replies[k].text); replies.splice(k, 1); }
    if (seat) {
      const S = seat;
      if (S.phase === 'approach') {
        S.t += dt; const k = Math.min(1, S.t / 0.5);
        player.lerpVectors(S.from, S.to, k * k * (3 - 2 * k));
        if (k === 1) {
          // The page's chair sitting: turn to the seat, play 坐下 (held), stop() plays it back to stand.
          // a2 makes the page's turn-back after standing land on the seat's facing, so nothing spins.
          body.chair = S.s; S.phase = 'sit';
          body.nav = { phase: 'turn', act: S.lie ? '躺下' : seatAction(body, S.s), pos: S.to.clone(), yaw: body.wrap.rotation.y, yaw0: body.wrap.rotation.y, stand: S.to.clone(), face: S.face, a2: S.face - 1.5 * Math.PI, t0: C.qt(body) };
        }
      } else if (body.nav?.phase === 'sit' && body.rig.layers.act?.m?.lie) {
        // Lying: turn from the side edge onto the lounger as the motion goes past sitting, both ways, so getting up
        // (the motion played back) turns back to the side before the page's own turn-back.
        const a = body.rig.layers.act, now = C.qt(body), len = a.m.len;
        const tt = a.ending ? Math.max(0, len - (now - a.endAt) * 1.5) : Math.min(len, now - a.t0);
        body.nav.yaw = S.face + turnTo(S.face, S.lieFace) * smoothK((tt - 2.4) / (len - 2.4));
      }
      // Once seated, the view eases round to where the body faces and a little down, so one sees one's own legs.
      if (S.phase === 'sit' && body.nav?.phase === 'sit' && !S.viewed) {
        if (!S.view) S.view = { yaw, pitch, t: 0 };
        S.view.t += dt;
        const k = smoothK(S.view.t / (S.lie ? 4.2 : 2.4)), want = body.wrap.rotation.y + (body.rig.facing.z < 0 ? 0 : Math.PI);
        yaw = S.view.yaw + turnTo(S.view.yaw, want) * k; pitch = S.view.pitch + ((S.lie ? -0.45 : -0.35) - S.view.pitch) * k;
        if (k >= 1) S.viewed = true;
      }
      if (S.phase === 'up' && !body.nav) endSeat();
      else if (S.phase === 'sit' && !body.nav) endSeat();
    }
    if (attention) {
      const A = attention;
      if (A.pair) {
        A.elapsed += dt;
        if (!body.inter) { const own = !A.ending && A.pair === 'carry'; dismiss(); say(own ? `${nameOf(A.i)} 自己下来了` : '互动结束'); }
        else if (!A.ending) {
          contact(A);
          if (!body.inter.travel && ['hand', 'carry'].includes(A.pair) && !body.nav &&
            body.inter.phase === (A.pair === 'hand' ? 'together' : 'carry')) {
            player.copy(body.wrap.position); body.manual.yaw = body.wrap.rotation.y;
            const origin = A.pair === 'carry' ? body.inter.from.pos : A.q.wrap.position;
            body.inter.travel = { offset: origin.clone().sub(player).setY(0), yaw: body.manual.yaw };
          }
          if (['together', 'carry'].includes(body.inter.phase)) A.hold += dt;
          if (!body.inter.travel && (A.hold >= 4 || A.elapsed > 20)) dismiss();
        }
      }
      else if (A.still) {
        if (A.q.inter) { dismiss(); say('互动结束'); }
        else if (A.walk && A.q.nav === A.walk) {
          const pos = A.walk.pos, viewer = active ? player : camera.position;
          const target = Math.atan2(viewer.x - pos.x, viewer.z - pos.z) - Math.atan2(A.q.rig.facing.x || 0, A.q.rig.facing.z);
          A.walk.yaw += THREE.MathUtils.clamp(turnTo(A.walk.yaw, target), -dt * 3, dt * 3);
        }
      }
      else if (A.q.nav || A.q.inter || (A.until && C.qt(A.q) >= A.until)) { dismiss(); say('互动结束'); }
      else if (!A.ready) {
        A.elapsed += dt; const turn = Math.atan2(Math.sin(A.target - A.from), Math.cos(A.target - A.from));
        const k = Math.min(1, A.elapsed / Math.max(0.35, Math.abs(turn) / 1.5)), ease = k * k * (3 - 2 * k);
        A.q.manual.yaw = A.from + turn * ease;
        if (k === 1) {
          A.ready = true; tag.textContent = nameOf(A.i);
          if (A.part === 'waist') openMenu([['carry', '抱起'], ['back', '从后面搂住']].map(([kind, label]) => ({ label, run: () => begin(A, kind) })));
          else if (A.part === 'menu') personMenu(A);
          else begin(A, A.part);
        }
      }
    }
    body.manual.walking = false;
    const travel = body.inter?.travel && !attention?.ending ? attention : null;
    const walkRadius = radius;
    const pairClear = (x, z, angle) => {
      if (!travel) return true;
      const next = C.pairGround(body, new THREE.Vector3(x, player.y, z), angle);
      const prev = C.pairGround(body, player, body.manual.yaw);
      if (!canStandBase(x, z, walkRadius, travel.q) || seatDepth(x, z, walkRadius) > 0 ||
        !canStandBase(next.x, next.z, radius, travel.q) || seatDepth(next.x, next.z) > 0 || Math.abs(next.y - prev.y) * m > 0.18) return false;
      if (travel.pair === 'carry') {
        // Carry the current head, hips and folded legs through the same turn, including the toes past the knees.
        const q = travel.q, size = q.rig.headBox.getSize(new THREE.Vector3());
        for (const name of ['Head', 'AllBody', 'LeftLowerLeg', 'RightLowerLeg', 'LeftFoot', 'RightFoot']) {
          const point = name === 'Head' ? q.rig.headBox.getCenter(new THREE.Vector3()).applyMatrix4(q.rig.restInv.Head).applyMatrix4(q.byName.Head.matrixWorld) : q.byName[name].getWorldPosition(new THREE.Vector3());
          point.sub(body.wrap.position).applyAxisAngle(new THREE.Vector3(0, 1, 0), angle - body.wrap.rotation.y);
          const r = name === 'Head' ? Math.max(size.x, size.y, size.z) / 2 : name.endsWith('Foot') ? 0.1 / m : radius;
          const n = Math.max(1, Math.ceil(Math.hypot(point.x, point.z) / radius));
          for (let i = 1; i <= n; i++) {
            const sx = x + point.x * i / n, sz = z + point.z * i / n;
            if (!canStandBase(sx, sz, r, q, true) || seatDepth(sx, sz, r) > 0) return false;
          }
        }
      }
      // Query the occupied span, not a large circle centred on just one of the two bodies.
      const n = Math.max(1, Math.ceil(Math.hypot(next.x - x, next.z - z) / radius));
      for (let i = 1; i < n; i++) {
        const sx = x + (next.x - x) * i / n, sz = z + (next.z - z) * i / n;
        if (!canStandBase(sx, sz, radius, travel.q) || seatDepth(sx, sz) > 0) return false;
      }
      return true;
    };
    if (travel) {
      // Sweep turns too: the partner must not rotate through a rail, wall or another person.
      const want = travel.turn ?? (keys.size ? yaw : body.manual.yaw);
      const turn = turnTo(body.manual.yaw, want), from = body.manual.yaw;
      delete travel.turn;
      const n = Math.ceil(Math.abs(turn) / 0.05);
      for (let i = 1; i <= n; i++) {
        const angle = from + turn * i / n;
        if (!pairClear(player.x, player.z, angle)) break;
        body.manual.yaw = angle;
      }
    }
    if (!active || !keys.size || (attention && !travel) || seat || talk || C.built?.props?.busy) return;
    let x = Number(keys.has('KeyD')) - Number(keys.has('KeyA')), z = Number(keys.has('KeyS')) - Number(keys.has('KeyW'));
    const len = Math.hypot(x, z); if (!len) return;
    const speed = 1.25 / m * Math.min(dt, 0.05) / len, dx = (x * Math.cos(yaw) + z * Math.sin(yaw)) * speed, dz = (-x * Math.sin(yaw) + z * Math.cos(yaw)) * speed;
    const pos = player;
    const before = pos.clone();
    // Small swept steps prevent tunnelling through a thin wall on a slow frame.
    const n = Math.ceil(Math.hypot(dx, dz) / (radius / 2));
    for (let i = 0; i < n; i++) {
      const allowed = (x, z) => canStandBase(x, z, walkRadius, travel?.q) && pairClear(x, z, body.manual.yaw) && (seatDepth(x, z) === 0 || seatDepth(x, z) < seatDepth(pos.x, pos.z)) &&
        Math.abs(C.built.standAt(x, z, radius).y - pos.y) * m <= 0.18;
      if (allowed(pos.x + dx / n, pos.z)) { pos.x += dx / n; pos.y = C.built.standAt(pos.x, pos.z, radius).y; }
      if (allowed(pos.x, pos.z + dz / n)) { pos.z += dz / n; pos.y = C.built.standAt(pos.x, pos.z, radius).y; }
    }
    if (canStandBase(pos.x, pos.z, walkRadius, travel?.q)) pos.y = C.built.standAt(pos.x, pos.z, radius).y;
    body.manual.walking = before.distanceToSquared(pos) > 1e-8; if (!travel) body.manual.yaw = yaw;
    // (11-08, user: "抱着她的时候没法走路": a pair that cannot pass stopped without a word. Held for a moment, it says why.)
    if (travel && !body.manual.walking) {
      travel.stuck = (travel.stuck || 0) + dt;
      if (travel.stuck > 0.4 && !travel.told) { travel.told = true; say(travel.pair === 'carry' ? '抱着她过不去：前面太窄或有东西挡着，换个方向或走到开阔处' : '两个人并排过不去：这里太窄，换个方向或走到开阔处'); }
    } else if (travel) { travel.stuck = 0; travel.told = false; }
  }
  // ---- "E 互动" beside the member one looks at, and the options kept with her. Checked about every 0.15 s, not each
  // frame, and only against the members' head-to-hips lines and a few floor queries -- never the yard's own models.
  const HINT_EVERY = 150, HINT_REACH = 2.2, HINT_GAP = 0.3, MENU_REACH = 3;
  let hinted = null, hintAt = -1e9;
  const hintTiming = { last: 0, worst: 0, runs: 0 };
  // A wall between the eye and her (the floor query says why a spot can't be stood on; furniture does not hide her).
  function walled(q) {
    const a = player, b = q.wrap.position, n = Math.max(1, Math.ceil(Math.hypot(b.x - a.x, b.z - a.z) * m / 0.25));
    for (let k = 1; k < n; k++) {
      const at = C.built?.standAt?.(a.x + (b.x - a.x) * k / n, a.z + (b.z - a.z) * k / n, 1);
      if (at && !at.ok && at.why === 'wall') return true;
    }
    return false;
  }
  // Where she is on the screen (beside the head), or null when behind or off it.
  function onScreen(q, up = 6) {
    const p = q.byName.Head.getWorldPosition(new THREE.Vector3()); p.y += up; p.project(camera);
    if (p.z < -1 || p.z > 1 || Math.abs(p.x) > 1 || Math.abs(p.y) > 1) return null;
    const rect = canvas.getBoundingClientRect();
    return { x: rect.left + (p.x + 1) * rect.width / 2, y: rect.top + (1 - p.y) * rect.height / 2 };
  }
  // A walker can pause for words. Paired interactions keep their own controls.
  function approachable(q) {
    if (q.inter) return false;
    const held = C.MOTIONS?.[q.rig?.layers?.act?.name];
    return !q.nav || canPause(q) || q.nav.phase === 'sit' || (!!held && (held.hold || held.loop) && !q.rig.layers.act.ending);
  }
  function hintFor() {
    if (!active || talk || menuItems || attention || seat || body.inter || body.nav || carrying() || photoOn()) return null;
    ray.setFromCamera(new THREE.Vector2(0, 0), camera);
    let best = null, bestD = Infinity;
    for (const [i, q] of C.people.entries()) {
      if (!q.wrap.visible || Math.hypot(q.wrap.position.x - player.x, q.wrap.position.z - player.z) * m > HINT_REACH) continue;
      const onRay = new THREE.Vector3(), onBody = new THREE.Vector3();
      const gap = ray.ray.distanceSqToSegment(q.byName.Head.getWorldPosition(new THREE.Vector3()), q.byName.AllBody.getWorldPosition(new THREE.Vector3()), onRay, onBody);
      const d = onRay.distanceTo(camera.position);
      if (gap * m * m > HINT_GAP ** 2 || d <= 0 || d >= bestD) continue;
      if (!approachable(q) || walled(q)) continue;
      best = i; bestD = d;
    }
    return best;
  }
  function watch() {
    const now = performance.now();
    if (now - hintAt >= HINT_EVERY) {
      hintAt = now;
      hinted = hintFor();
      const ms = performance.now() - now;
      hintTiming.last = ms; hintTiming.worst = Math.max(hintTiming.worst, ms); hintTiming.runs++;
      // Options open beside her close by themselves (only they: nothing else is let go) once she has left, is out of
      // sight or behind a wall, or one has walked off (a little further than the hint's reach, so it does not flicker).
      const A = attention;
      if (menuItems && A && !A.pair) {
        const far = active && Math.hypot(A.q.wrap.position.x - player.x, A.q.wrap.position.z - player.z) * m > MENU_REACH;
        if (!A.q.wrap.visible || far || !onScreen(A.q) || (active && walled(A.q))) dismiss();
      }
    }
    const at = hinted !== null ? onScreen(C.people[hinted]) : null;
    eHint.classList.toggle('show', !!at);
    if (at) { eHint.style.left = `${at.x + 28}px`; eHint.style.top = `${at.y}px`; }
    if (menuItems && menuAside && attention) {
      const p = onScreen(attention.q, -12);
      if (p) {
        // (kept whole on the screen: pushed in from the edges)
        const w = menu.offsetWidth, h = menu.offsetHeight, W = innerWidth, H = innerHeight;
        const x = p.x + 40 + w > W - 12 ? p.x - 40 - w : p.x + 40;
        Object.assign(menu.style, { left: `${Math.max(12, Math.min(W - w - 12, x))}px`, top: `${Math.max(12, Math.min(H - h - 12, p.y - h / 2))}px`, bottom: '', transform: 'none' });
      }
    }
  }
  function afterPose() {
    // (once the yard is ready, not while it is still being built)
    if (!introShown && window.__ready) { introShown = true; setTimeout(() => showIntro('<kbd>T</kbd>对大家说<kbd>P</kbd>拍照<kbd>V</kbd>切换视角<kbd>R</kbd>我的动作<kbd>M</kbd>时辰和音乐'), 1500); }
    // In first person one looks down at one's own body as a person does, standing, walking, seated or lying (user: this
    // is how members will see out of their own eyes later). Paired actions use the same head-mounted lens.
    body.wrap.visible = true;
    for (const o of body.wrap.children) if (o.isSprite) o.visible = !active;
    headHidden = active;
    if (active) {
      // The lens sits at the real eye and turns with the head; nothing moves it aside to clear the view.
      const H = body.byName.Head, eyePoint = eyeAt.clone().applyMatrix4(H.matrixWorld);
      camera.position.copy(eyePoint);
      camera.quaternion.copy(H.getWorldQuaternion(new THREE.Quaternion()).multiply(lensOff));
      if (seat?.lie) levelLying();
      camera.updateMatrixWorld(true);
      if (attention?.ready && attention.touch) {
        const A = attention, q = A.q, target = q.byName.Head.getWorldPosition(new THREE.Vector3()); target.y += 2;
        const look = camera.clone(); look.lookAt(target);
        const elapsed = C.MOTIONS[A.touch === 'head' ? '被摸头' : '被摸脸'].len + 0.4 - (A.until - C.qt(q));
        const k = Math.min(1, elapsed / 0.6, (A.until - C.qt(q)) / 0.5);
        camera.quaternion.slerp(look.quaternion, Math.max(0, k));
        // A small optical push-in keeps the body on safe ground; it never moves through walls.
        if (A.touch) { camera.fov = A.fov - 9 * Math.max(0, k); camera.updateProjectionMatrix(); }
      }
      // OrbitControls.update also runs while disabled; keep its target on our sightline.
      controls.target.copy(camera.position).add(camera.getWorldDirection(new THREE.Vector3()));
    }
    if (attention?.ready) {
      const q = attention.q, point = q.byName.Head.getWorldPosition(new THREE.Vector3()); point.y += 10; point.project(camera);
      const rect = canvas.getBoundingClientRect();
      tag.hidden = point.z < -1 || point.z > 1 || Math.abs(point.x) > 1 || Math.abs(point.y) > 1;
      tag.style.left = `${rect.left + (point.x + 1) * rect.width / 2}px`;
      tag.style.top = `${rect.top + (1 - point.y) * rect.height / 2}px`;
    }
    bubbles.update();
    watch();
  }
  function clicked(ev) {
    if (ev.button !== 0 || !C.W || carrying() || photoOn()) return;
    if (attention?.pair) return;
    const rect = canvas.getBoundingClientRect(), locked = document.pointerLockElement === canvas;
    ray.setFromCamera(new THREE.Vector2(locked ? 0 : (ev.clientX - rect.left) / rect.width * 2 - 1, locked ? 0 : -(ev.clientY - rect.top) / rect.height * 2 + 1), camera);
    ray.layers.mask = camera.layers.mask;
    const hit = ray.intersectObjects(scene.children, true).find(h => { let o = h.object; while (o) { if (!o.visible) return false; o = o.parent; } return true; });
    if (!hit) { dismiss(); return; }
    const ancestors = []; for (let o = hit.object; o; o = o.parent) ancestors.push(o);
    const i = C.people.findIndex(q => ancestors.includes(q.wrap));
    if (i < 0) { dismiss(); return; }
    const part = bodyPart(hit) || (active || canPause(C.people[i]) ? 'menu' : null);
    if (!part) return;
    if (active && hit.distance * m > 2.2) { dismiss(); say('请走近一些再互动（2.2 米内）'); return; }
    selectPerson(i, part, true);
  }

  canvas.addEventListener('click', clicked);
  canvas.addEventListener('contextmenu', ev => { if (active) ev.preventDefault(); });
  canvas.addEventListener('pointerdown', ev => {
    if (!active || ev.button !== 2) return;
    if (carrying()) { ev.preventDefault(); const lock = canvas.requestPointerLock(); if (lock?.catch) lock.catch(() => {}); return; }
    ev.preventDefault(); if (!menuItems && !talk && !attention?.pair) dismiss();
    const lock = canvas.requestPointerLock(); if (lock?.catch) lock.catch(() => say('鼠标锁定未成功，请再右键一次'));
  });
  document.addEventListener('mousemove', ev => {
    if (!active || document.pointerLockElement !== canvas) return;
    if (seat?.lie) { lieLook(-ev.movementX * 0.002, ev.movementY * -0.002); return; }
    yaw -= ev.movementX * 0.002; pitch = THREE.MathUtils.clamp(pitch - ev.movementY * 0.002, -1.45, 1.45);
  });
  // Lying, the mouse moves the look the way it moves on the screen: right is right and up is up, wherever one looks
  // (user: in bed, looking up, the mouse swung the view round as if over a ball and was hard to turn; turning about the
  // room's upright spins the picture when the look is the upright. Straight up the screen's up is the head end, so
  // sideways still turns toward the sides of the bed and down toward the feet.)
  // (11-08, user: lying, turning the view "有点抽象". Measured: turned to a side the room stood on its side, and a drag
  //  across the diagonal went up to 66° off the mouse's way and tipped the picture 17°. The look was kept in the chest's
  //  frame, the picture in the head's; now both follow the screen, and levelLying rights the picture.)
  const spin = new THREE.Quaternion();
  function lieLook(dSide, dUp) {
    const f = camera.getWorldDirection(new THREE.Vector3());
    const up = new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion), right = new THREE.Vector3(1, 0, 0).applyQuaternion(camera.quaternion);
    f.applyQuaternion(spin.setFromAxisAngle(up, dSide)).applyQuaternion(spin.setFromAxisAngle(right, dUp));
    yaw = Math.atan2(-f.x, -f.z); pitch = Math.asin(THREE.MathUtils.clamp(f.y, -1, 1));
  }
  // The picture's up while lying. Looking at the ceiling there is no upright to keep, so it is the head's own (the head
  // end at the top of the screen); as the look comes down toward the walls the room rights itself, as one's eyes and
  // inner ear do it -- lying with the head turned, the walls do not stand on their side. Only the picture turns about
  // the look: where one looks, and the neck's limits, stay the head's.
  // (from about 8° off the ceiling to 60°: lying, the neck turned to its limit brings the look down only to about 60°, so
  //  the picture must be upright by then; over 32°..70° it turned up to 5° for each 1.15° of look and seemed to spin.
  //  Away from the ceiling the mouse then works as standing does: right turns round, down looks down.)
  const LEVEL_FROM = 0.99, LEVEL_TO = 0.5, levelM = new THREE.Matrix4(), ORIGIN = new THREE.Vector3();
  function levelLying() {
    const f = camera.getWorldDirection(new THREE.Vector3()), k = THREE.MathUtils.smoothstep(LEVEL_FROM - f.y, 0, LEVEL_FROM - LEVEL_TO);
    if (k <= 0) return;
    const own = new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion);
    const upright = new THREE.Vector3(0, 1, 0).addScaledVector(f, -f.y);
    if (upright.lengthSq() < 1e-6) return;
    const want = own.lerp(upright.normalize(), k).addScaledVector(f, -own.dot(f));
    if (want.lengthSq() < 1e-6) return;
    camera.quaternion.setFromRotationMatrix(levelM.lookAt(ORIGIN, f, want.normalize()));
  }
  const uiHint = document.getElementById('yard-ui-hint');
  uiHint.onclick = () => { uiHint.hidden = true; };
  addEventListener('keydown', ev => {
    // While an input method is composing, every key (Esc and Enter included) belongs to it.
    if (ev.isComposing || ev.keyCode === 229) return;
    if (carrying() && !['KeyW', 'KeyA', 'KeyS', 'KeyD'].includes(ev.code)) return;
    if (ev.code === 'Escape') { ev.preventDefault(); lostLock = 0; if (!ev.repeat) escapeLayer(); return; }
    if (/INPUT|TEXTAREA|SELECT/.test(ev.target.tagName) || ev.target.isContentEditable) return;
    const plain = !ev.ctrlKey && !ev.altKey && !ev.metaKey;
    if (ev.code === 'KeyH' && plain) {
      ev.preventDefault();
      if (!ev.repeat) { document.body.classList.toggle('yard-ui-hidden'); uiHint.hidden = false; }
      return;
    }
    // A menu takes its own keys first, in either view.
    if (menuItems) {
      const n = /^(Digit|Numpad)([1-9])$/.exec(ev.code);
      if (n) { ev.preventDefault(); choose(Number(n[2]) - 1); return; }
      if (ev.code === 'ArrowDown' || ev.code === 'ArrowUp') { ev.preventDefault(); menuPick = (menuPick + (ev.code === 'ArrowDown' ? 1 : -1) + menuItems.length) % menuItems.length; markMenu(); return; }
      if ((ev.code === 'KeyE' || ev.code === 'Enter') && !ev.repeat) { ev.preventDefault(); choose(menuPick); return; }
    }
    // T or Enter: say something to everyone. P: the camera. V: first person or the whole yard. M and the like: the
    // page's own menus. While the camera counts or shows its picture, none of them open.
    if ((ev.code === 'KeyT' || ev.code === 'Enter') && plain) { ev.preventDefault(); if (!ev.repeat) broadcastTalk(); return; }
    if (ev.code === 'KeyP' && plain) {
      ev.preventDefault();
      if (!ev.repeat && canOpen() && !attention && !body.inter && api.photo) { keys.clear(); api.photo.take(); }
      return;
    }
    if (ev.code === 'KeyV' && plain) { ev.preventDefault(); if (!ev.repeat && !photoOn()) toggle(); return; }
    if (menuKeys[ev.code] && plain) {
      ev.preventDefault();
      if (!ev.repeat && canOpen() && !attention && !seat && !body.inter) { const items = menuKeys[ev.code](); if (items?.length) openMenu(items); }
      return;
    }
    if (!active) return;
    if (ev.code === 'KeyR' && plain) {
      ev.preventDefault();
      if (!ev.repeat && canOpen() && !seat && !attention && !body.inter && !body.nav) selfMenu();
      return;
    }
    if (photoOn() && !['KeyW', 'KeyA', 'KeyS', 'KeyD'].includes(ev.code)) return;
    if (ev.code === 'KeyF' && !ev.repeat && !ev.ctrlKey && !ev.altKey && !ev.metaKey) {
      ev.preventDefault();
      if (attention || seat || talk || menuItems || body.inter || carrying()) return;
      const props = C.built?.props, hit = props?.pick(camera);
      if (hit) { stopSelf(); props.begin(hit.prop.id, true); } else say('请对准两米内的家具再按 F');
      return;
    }
    if (ev.code === 'KeyE' && !ev.repeat && !ev.ctrlKey && !ev.altKey && !ev.metaKey) { ev.preventDefault(); interact(); return; }
    if (['KeyW', 'KeyA', 'KeyS', 'KeyD'].includes(ev.code)) { ev.preventDefault(); stopSelf(); keys.add(ev.code); }
  });
  addEventListener('keyup', ev => keys.delete(ev.code)); addEventListener('blur', () => keys.clear());
  document.addEventListener('visibilitychange', () => { if (document.hidden) keys.clear(); });
  document.addEventListener('pointerlockchange', () => {
    keys.clear();
    // Browsers may release the lock on Esc without passing the key on; count it as one Esc unless we released it.
    if (document.pointerLockElement !== canvas && !selfUnlock && document.hasFocus() && (menuItems || talk || seat || attention)) lostLock = performance.now();
    selfUnlock = false;
  });
  // Talk wiring: outgoing lines arrive as window 'yard:say' events (or api.onSay); incoming ones go to api.receive.
  // photo: the page's camera (yard_photo.js: take, cancel, phase). menuKeys: { KeyM: () => items } menus the page adds.
  const api = { step, turnHead, afterPose, canStand, receive, onSay: null, bubbles, photo: null, menuKeys, say,
    get hinted() { return hinted; }, get hintTiming() { return { ...hintTiming }; },
    // (tests: check the hint and the options' closing now, not at the next 0.15 s)
    watchNow() { hintAt = -1e9; watch(); },
    // (tests: E on a seat or a bed, and getting up again)
    sitDown, lieDown, standUp,
    // (how far the head is turned from where the motion holds it, in degrees: left +, up +)
    get neck() { return { side: neck.side * 180 / Math.PI, up: neck.up * 180 / Math.PI }; }, get nearClip() { return nearPlane; },
    lookAt(point) {
      const d = point.clone().sub(camera.position); yaw = Math.atan2(-d.x, -d.z); pitch = Math.atan2(d.y, Math.hypot(d.x, d.z));
      // (standing free, a look past the neck turns the body to face it at once)
      const off = turnTo(body.wrap.rotation.y + (body.rig.facing.z < 0 ? 0 : Math.PI), yaw);
      if (active && !seat && !attention && !body.nav && !body.inter && Math.abs(off) > NECK_SIDE) body.manual.yaw = body.wrap.rotation.y + off;
    },
    get position() { return player; }, get active() { return active; }, get thirdPerson() { return false; }, get eyeHeightMeters() { return eye * m; }, get eyeLocal() { return eyeAt.clone(); }, get headHidden() { return headHidden; },
    get layer() { return photoOn() ? 'photo' : talk ? 'talk' : menuItems ? 'menu' : seat ? 'seat' : attention ? 'attention' : 'none'; },
    get seated() { return seat?.phase === 'sit' && body.nav?.phase === 'sit'; } };
  window.__yardInput = api;
  return api;
}

// Current browser regression checks replace the retired greeting-menu tests in yard_input.test.js.
// Fresh dyn.html?anim=idle: (await import('./yard_input.js')).runYardPersonChecks([0,1,2,3])
export function runYardPersonChecks(indices = [0, 1, 2, 3]) {
  const input = window.__yardInput, people = window.__people, body = window.__avatar, m = window.__YARD.metersPerUnit;
  if (people.some(p => p.inter || p.nav) || body.inter) throw new Error('Use a fresh idle page');
  const paused = window.__pause, active = input.active, checks = [];
  const query = new URLSearchParams(location.search), roster = JSON.parse(query.get('roster') || '[]');
  const copies = (query.get('perf') || '').split(',').slice(0, 2).filter(id => roster.some(r => r.member === id)).length;
  const saved = people.map(p => ({ manual: p.manual, pos: p.wrap.position.clone(), yaw: p.wrap.rotation.y }));
  const original = body.manual.pos.clone(), originalYaw = body.manual.yaw;
  const frame = n => window.__bench(n, undefined, undefined, false);
  const escape = () => dispatchEvent(new KeyboardEvent('keydown', { code: 'Escape', bubbles: true }));
  const check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw new Error(`${name}: ${document.querySelector('[data-status]').textContent}; player phase ${body.inter?.phase}`); };
  const menu = document.querySelector('#yard-input [data-menu]'), canvas = document.querySelector('canvas');
  const ownLens = () => {
    const H = body.byName.Head, off = body.rig.rest.Head.mq.clone().invert().multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), body.rig.facing.z < 0 ? 0 : Math.PI));
    return input.active && input.headHidden && !input.thirdPerson && Math.abs(window.__cam.near * m - 0.12) < 1e-6 &&
      window.__cam.position.distanceTo(input.eyeLocal.applyMatrix4(H.matrixWorld)) < 1e-5 &&
      window.__cam.quaternion.angleTo(H.getWorldQuaternion(new THREE.Quaternion()).multiply(off)) < 1e-3;
  };
  const clickPart = (q, part, hair = false) => {
    const mesh = q.mesh, ix = mesh.geometry.index, rect = canvas.getBoundingClientRect(), ray = new THREE.Raycaster();
    mesh.computeBoundingSphere();
    for (let k = 0; k < ix.count; k += 3) {
      const a = ix.getX(k), b = ix.getX(k + 1), c = ix.getX(k + 2), face = { a, b, c };
      if (bodyPart({ object: mesh, face }) !== part) continue;
      if (hair && !isHair(mesh.skeleton.bones[mesh.userData.owner[a]])) continue;
      const point = [a, b, c].reduce((v, i) => v.add(mesh.getVertexPosition(i, new THREE.Vector3())), new THREE.Vector3()).divideScalar(3);
      mesh.localToWorld(point); const projected = point.project(window.__cam);
      if (Math.abs(projected.x) >= 1 || Math.abs(projected.y) >= 1 || projected.z < -1 || projected.z > 1) continue;
      const event = new MouseEvent('click', { button: 0, clientX: rect.left + (projected.x + 1) * rect.width / 2, clientY: rect.top + (1 - projected.y) * rect.height / 2, bubbles: true });
      ray.setFromCamera(new THREE.Vector2((event.clientX - rect.left) / rect.width * 2 - 1, -(event.clientY - rect.top) / rect.height * 2 + 1), window.__cam);
      const hit = ray.intersectObjects(people.map(p => p.wrap), true)[0];
      if (!hit || hit.object !== mesh || bodyPart(hit) !== part || (hair && !isHair(mesh.skeleton.bones[mesh.userData.owner[hit.face.a]]))) continue;
      canvas.dispatchEvent(event);
      return true;
    }
    return false;
  };
  window.__pause = true;
  if (!active) document.querySelector('#yard-input [data-mode]').click();
  try {
    checkBodyParts(people);
    check('player owns a separate body and skeleton', !people.includes(body) && people.every(p => body.mesh.skeleton !== p.mesh.skeleton) && body.id === 'user' && people.length === roster.length + copies);
    for (const i of indices) {
      const q = people[i];
      for (const kind of ['hair', 'face', 'hand', 'carry', 'back']) {
        escape(); frame(100);
        people.forEach((p, j) => { p.manual = { pos: new THREE.Vector3(200 + j * 25, 0, 160), yaw: 0, walking: false }; });
        const prior = q.manual, direction = window.__cam.getWorldDirection(new THREE.Vector3()).setY(0).normalize();
        prior.pos.set(0, 0, 80); prior.yaw = Math.atan2(direction.x, direction.z);
        body.manual.pos.copy(prior.pos).addScaledVector(direction, -36); body.manual.yaw = window.__cam.rotation.y; frame(2);
        input.lookAt(q.wrap.position.clone().add(new THREE.Vector3(0, 40, 0))); frame(2);
        check(`${i + 1} ${kind}: real triangle click`, clickPart(q, kind === 'hair' ? 'head' : ['carry', 'back'].includes(kind) ? 'waist' : kind, kind === 'hair'));
        frame(150);
        if (['carry', 'back'].includes(kind)) {
          check(`${i + 1} waist offers two actions`, [...menu.querySelectorAll('button')].map(b => b.textContent).join(',') === '抱起,从后面搂住');
          [...menu.querySelectorAll('button')].find(b => b.textContent === (kind === 'carry' ? '抱起' : '从后面搂住')).click();
        }
        if (['hand', 'carry', 'back'].includes(kind)) {
          let n = 0, attached = true;
          while (body.inter && !['together', 'carry'].includes(body.inter.phase) && n++ < 900) { frame(1); attached = attached && ownLens(); }
          check(`${i + 1} ${kind}: approach keeps the lens on the eyes`, attached);
          // The follow-camera assertion is retired: paired actions now keep the same eye-mounted lens throughout.
          check(`${i + 1} ${kind}: both bodies animate in first person`, body.inter?.kind === kind && ['together', 'carry'].includes(body.inter.phase) && ownLens() && body.wrap.visible &&
            !!(body.rig.layers.up || body.rig.layers.act) && !!(q.rig.layers.up || q.rig.layers.act));
          if (kind === 'back') {
            const camera=window.__cam, at=camera.position.clone(), geo=q.mesh.geometry, range={...geo.drawRange};
            const headBones=new Set();q.byName.Head.traverse(b=>headBones.add(b));
            const bones=q.mesh.skeleton.bones,owner=q.mesh.userData.owner,ix=geo.index;
            const drawn=()=>{
              let head=0,body=0;
              for(let t=geo.drawRange.start;t<Math.min(ix.count,geo.drawRange.start+geo.drawRange.count);t++){
                if(headBones.has(bones[owner[ix.getX(t)]]))head++;else body++;
              }
              return {head,body};
            };
            const full=drawn(),drawFor=cam=>{
              q.mesh.onBeforeRender(null,null,cam,geo);
              try{return drawn();}finally{q.mesh.onAfterRender(null,null,cam,geo);}
            };
            check(`${i + 1} back: partner has head, hair and body geometry`,full.head>0 && full.body>0);
            try {
              // Exercise the worst overlap: the eye is inside the partner's head.
              camera.position.copy(q.byName.Head.getWorldPosition(new THREE.Vector3()));
              const near=drawFor(camera);
              check(`${i + 1} back: close head is undrawn in own lens`,geo.drawRange.count===range.count && near.head===0 && near.body===full.body);
              check(`${i + 1} back: head restored after drawing`,geo.drawRange.start===range.start && drawn().head===full.head);
              const other=drawFor(camera.clone());
              check(`${i + 1} back: other lens keeps the head`,other.head===full.head && other.body===full.body);
              camera.position.x+=0.61/m;
              const far=drawFor(camera);
              check(`${i + 1} back: distant own lens keeps the head`,far.head===full.head && far.body===full.body);
            } finally {camera.position.copy(at);}
          }
          if (kind === 'carry') check(`${i + 1} carry lifts member`, Math.min(...['LeftLowerLeg', 'RightLowerLeg'].map(n => q.byName[n].getWorldPosition(new THREE.Vector3()).y)) > prior.pos.y + 12);
          // Walking pairs persist until released; the stationary back hug keeps its old duration.
          if (kind !== 'back') {
            frame(300);
            const handName = body.rig.layers.up?.name === '牵手左' ? 'LeftHand' : 'RightHand';
            const held = kind === 'hand' ? body.byName[handName] : q.byName.UpperBody;
            input.lookAt(held.getWorldPosition(new THREE.Vector3())); frame(2);
            const down = held.getWorldPosition(new THREE.Vector3()).project(window.__cam);
            check(`${i + 1} ${kind}: looking down shows the held hand or carried member (${down.toArray().map(v => v.toFixed(3))})`, ownLens() && Math.abs(down.x) < 1 && Math.abs(down.y) < 1 && down.z > -1 && down.z < 1);
            input.step(21);
            check(`${i + 1} ${kind}: stays held beyond twenty seconds`, !!body.inter?.travel && !body.rig.layers.up?.ending);
            const pair = body.inter, up = body.rig.layers.up, act = body.rig.layers.act;
            dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyR', bubbles: true }));
            document.querySelector('[data-self-play]').click(); document.querySelector('[data-self-stop]').click();
            canvas.dispatchEvent(new MouseEvent('click', { button: 0, bubbles: true }));
            check(`${i + 1} ${kind}: solo controls and empty clicks preserve pair`, body.inter === pair && body.rig.layers.up === up && body.rig.layers.act === act);
            input.lookAt(window.__cam.position.clone().add(new THREE.Vector3(0, 0, -1e5).applyAxisAngle(new THREE.Vector3(0, 1, 0), body.manual.yaw))); frame(2);
            const start = body.wrap.position.clone(), hers = q.wrap.position.clone();
            dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyW', bubbles: true })); frame(24);
            dispatchEvent(new KeyboardEvent('keyup', { code: 'KeyW', bubbles: true })); frame(2);
            const moved = body.wrap.position.clone().sub(start), followed = q.wrap.position.clone().sub(hers);
            check(`${i + 1} ${kind}: player leads and both move equally`, moved.length() * m > 0.35 && moved.distanceTo(followed) < 0.01 && body.wrap.position.distanceTo(body.manual.pos) < 0.01);
            if (kind === 'hand') check(`${i + 1} hand: both walking bases stop after keyup`, !body.manual.walking && !q.manual.walking);
            const lock = Object.getOwnPropertyDescriptor(document, 'pointerLockElement'), request = canvas.requestPointerLock;
            const oldYaw = body.manual.yaw, oldPos = body.manual.pos.clone(), oldHers = q.wrap.position.clone();
            try {
              let locks = 0; canvas.requestPointerLock = () => { locks++; return Promise.resolve(); };
              canvas.dispatchEvent(new MouseEvent('pointerdown', { button: 2, bubbles: true }));
              Object.defineProperty(document, 'pointerLockElement', { configurable: true, value: canvas });
              document.dispatchEvent(new MouseEvent('mousemove', { movementX: 180, movementY: 0, bubbles: true })); frame(2);
              check(`${i + 1} ${kind}: a small look turns only the head`, ownLens() && Math.abs(body.manual.yaw - oldYaw) < 1e-6 && q.wrap.position.distanceTo(oldHers) < 1e-5);
              document.dispatchEvent(new MouseEvent('mousemove', { movementX: 650, movementY: 0, bubbles: true })); frame(3);
              check(`${i + 1} ${kind}: right mouse turns both without releasing`, locks === 1 && body.inter === pair &&
                Math.abs(body.manual.yaw - oldYaw) > 0.1 && body.manual.pos.distanceTo(oldPos) < 1e-6 && q.wrap.position.distanceTo(oldHers) > 0.1);
            } finally {
              canvas.requestPointerLock = request;
              if (lock) Object.defineProperty(document, 'pointerLockElement', lock); else delete document.pointerLockElement;
            }
            // Test the real map query with a narrow corridor: one body fits, the pair does not.
            input.lookAt(window.__cam.position.clone().add(new THREE.Vector3(0, 0, -1e5).applyAxisAngle(new THREE.Vector3(0, 1, 0), body.manual.yaw))); frame(2);
            const world = window.__world, originalStand = world.standAt;
            const at = body.manual.pos.clone(), axis = new THREE.Vector3(0, 0, -1).applyAxisAngle(new THREE.Vector3(0, 1, 0), body.manual.yaw);
            const across = new THREE.Vector3(-axis.z, 0, axis.x);
            world.standAt = (x, z, r) => Math.abs((x - at.x) * across.x + (z - at.z) * across.z) + r > 0.3 / m ? { ok: false, why: 'wall' } : originalStand(x, z, r);
            try {
              dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyW', bubbles: true })); frame(10);
              check(`${i + 1} ${kind}: wider pair cannot enter single-body corridor`, body.manual.pos.distanceTo(at) < 1e-6);
            } finally { world.standAt = originalStand; dispatchEvent(new KeyboardEvent('keyup', { code: 'KeyW', bubbles: true })); }
            // Door widths are clear space between jambs; the new house data stays owned by the world.
            let carryCenter = 0, carryWidth = 0;
            if (kind === 'carry') {
              const edges = [-0.2 / m, 0.2 / m], size = q.rig.headBox.getSize(new THREE.Vector3());
              for (const name of ['Head', 'AllBody', 'LeftLowerLeg', 'RightLowerLeg', 'LeftFoot', 'RightFoot']) {
                const point = name === 'Head' ? q.rig.headBox.getCenter(new THREE.Vector3()).applyMatrix4(q.rig.restInv.Head).applyMatrix4(q.byName.Head.matrixWorld) : q.byName[name].getWorldPosition(new THREE.Vector3());
                const x = point.sub(at).dot(across);
                const pad = name === 'Head' ? Math.max(size.x, size.y, size.z) / 2 : name.endsWith('Foot') ? 0.1 / m : 0.2 / m;
                edges.push(x - pad, x + pad);
              }
              carryCenter = (Math.min(...edges) + Math.max(...edges)) / 2;
              carryWidth = (Math.max(...edges) - Math.min(...edges)) * m;
              check(`${i + 1} carry: held body fits within 1.4 metres (${carryWidth.toFixed(3)})`, carryWidth < 1.4);
            }
            for (const width of [1.3, 1.4]) {
              const from = body.manual.pos.clone(), partner = window.__people[i].wrap.position;
              const center = kind === 'hand' ? from.clone().add(partner).multiplyScalar(0.5) : from.clone().addScaledVector(across, carryCenter);
              world.standAt = (x, z, r) => Math.abs((x - center.x) * across.x + (z - center.z) * across.z) + r > width / 2 / m ? { ok: false, why: 'wall' } : originalStand(x, z, r);
              try {
                dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyW', bubbles: true })); frame(10);
                dispatchEvent(new KeyboardEvent('keyup', { code: 'KeyW', bubbles: true })); frame(1);
                const distance = body.manual.pos.distanceTo(from) * m, fits = width >= carryWidth;
                check(`${i + 1} ${kind}: ${width} metre doorway respects occupied width (${carryWidth.toFixed(3)}, moved ${distance.toFixed(3)})`, (fits ? distance > 0.15 : distance < 1e-6) && ownLens());
              } finally { world.standAt = originalStand; body.manual.pos.copy(from); frame(2); }
            }
            // A third person remains solid, even though the partner is excluded from collision.
            const blocker = people.find(p => p !== q), away = blocker.manual.pos.clone();
            blocker.manual.pos.copy(at).addScaledVector(axis, 0.39 / m); frame(1);
            dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyW', bubbles: true })); frame(10);
            dispatchEvent(new KeyboardEvent('keyup', { code: 'KeyW', bubbles: true }));
            check(`${i + 1} ${kind}: third person still blocks pair`, body.manual.pos.distanceTo(at) < 1e-6);
            blocker.manual.pos.copy(away); frame(1);
          }
          const releasedAt = kind === 'carry' ? body.inter.from.pos.clone() : q.wrap.position.clone();
          if (kind === 'hand') menu.querySelector('button').click();
          else { escape(); escape(); }
          frame(110);
          check(`${i + 1} ${kind}: release restores first person and grounded member`, !body.inter && !q.inter && !input.thirdPerson && input.headHidden && q.manual === prior &&
            Math.abs(q.wrap.position.y - window.__world.standAt(q.wrap.position.x, q.wrap.position.z, 0.2 / m).y) < 1e-5);
          check(`${i + 1} ${kind}: release keeps the new location`, q.wrap.position.distanceTo(releasedAt) < 0.01);
          if (kind === 'back') {
            check(`${i + 1} back: bodies separate before control returns`, body.wrap.position.distanceTo(q.wrap.position) >= 12);
            const camera=window.__cam,eye=camera.position.clone(),geo=q.mesh.geometry,range={...geo.drawRange};
            try {
              camera.position.copy(q.byName.Head.getWorldPosition(new THREE.Vector3()));
              q.mesh.onBeforeRender(null,null,camera,geo);
              check(`${i + 1} back: released partner keeps the whole head even close to the lens`,geo.drawRange.start===range.start && geo.drawRange.count===range.count);
            } finally {q.mesh.onAfterRender(null,null,camera,geo);camera.position.copy(eye);}
            const at = body.manual.pos.clone();
            dispatchEvent(new KeyboardEvent('keydown', {code:'KeyS',bubbles:true})); frame(15);
            dispatchEvent(new KeyboardEvent('keyup', {code:'KeyS',bubbles:true}));
            check(`${i + 1} back: can walk away after release`, body.manual.pos.distanceTo(at)*m > 0.05);
          }
        } else {
          let n = 0;
          while (body.inter && body.inter.phase !== 'together' && n++ < 900) frame(1);
          check(`${i + 1} ${kind}: selected reaction replaces old menu`, q.rig.layers.act?.name === (kind === 'hair' ? '被摸头' : '被摸脸') && !menu.childElementCount);
          frame(60);
          const target = body.pairSpot('右'), hand = body.byName.RightHand.getWorldPosition(new THREE.Vector3());
          check(`${i + 1} ${kind}: own arm reaches the moving head with the eye lens attached`, body.rig.layers.up?.name === (kind === 'hair' ? '摸头' : '摸脸') && target && hand.distanceTo(target) * m < 0.06 && ownLens());
          input.lookAt(target); frame(2);
          const screen = hand.clone().project(window.__cam);
          check(`${i + 1} ${kind}: touching hand is in the first-person picture`, Math.abs(screen.x) < 1 && Math.abs(screen.y) < 1 && screen.z > -1 && screen.z < 1);
          escape(); frame(30);
          check(`${i + 1} ${kind}: Esc restores member`, q.manual === prior && !menu.childElementCount);
        }
      }
    }
  } finally {
    escape(); frame(120);
    people.forEach((p, i) => { p.manual = saved[i].manual; p.wrap.position.copy(saved[i].pos); p.wrap.rotation.y = saved[i].yaw; });
    body.manual.pos.copy(original); body.manual.yaw = originalYaw; frame(1);
    if (!active) document.querySelector('#yard-input [data-mode]').click();
    window.__pause = paused;
  }
  return checks;
}

// Navigation regression on the loaded map: four bodies, every house entrance, both directions.
export function runYardWalkChecks() {
  const nav = window.__yardNav, W = window.__YARD, H = W.house, people = window.__people, checks = [];
  const saved = people.map(p => ({ pos: p.wrap.position.clone(), yaw: p.wrap.rotation.y, roam: p.roam }));
  const check = (name, ok) => { checks.push({ name, ok }); if (!ok) throw new Error(name); };
  try {
    const nodes = nav.nodes;
    check('lawn furniture footprints removed', !window.__FURN.some(f => f.min.x < 30 && f.max.x > -70 && f.min.y < 40 && f.max.y > -60));
    for (let i = 0; i < 4; i++) {
      const p = people[i]; people.forEach((q, j) => { if (q !== p) q.wrap.position.set(220 + j * 25, 0, 180); });
      for (let j = 0; j < H.steps.length; j++) {
        const step = H.steps[j], center = new THREE.Vector3((step.x0 + step.x1) / 2, 0, (step.z0 + step.z1) / 2);
        const nearest = on => nodes.filter(c => c.on === on && (on !== 'house' || Math.abs(c.pos.y - H.floor) < 0.01)).sort((a, b) => a.pos.distanceToSquared(center) - b.pos.distanceToSquared(center))[0];
        const grass = nearest('grass').pos, house = nearest('house').pos;
        for (const [from, to, direction] of [[grass, house, 'up'], [house, grass, 'down']]) {
          p.wrap.position.copy(from); const path = nav.route(from, to); check(`${i + 1} stairs ${j + 1} ${direction}: reachable`, path.length > 0);
          p.roam = { path, next: 0, retry: 0 }; let count = 0, errors = 0, tread = false;
          while (p.roam.path.length && count++ < 6000) {
            nav.roam(p, 38, 1 / 60); const floor = window.__world.standAt(p.wrap.position.x, p.wrap.position.z, nav.radius);
            if (!floor.ok || Math.abs(p.wrap.position.y - floor.y) > 1e-5) errors++;
            if (p.wrap.position.y > 0 && p.wrap.position.y < H.floor) tread = true;
          }
          check(`${i + 1} stairs ${j + 1} ${direction}: follows tread and floor without sinking`, !p.roam.path.length && errors === 0 && tread && p.wrap.position.distanceTo(to) < 0.12);
        }
      }
      const target = nodes.find(c => c.on === 'house' && c.pos.y === H.floor).pos.clone();
      const N = { pos: target.clone().add(new THREE.Vector3(0.01, 0, 0)), yaw: 0 };
      check(`${i + 1} walkStep arrival retains floor height`, window.__walkStep(p, N, target.clone().setY(0), 1 / 60) && Math.abs(N.pos.y - H.floor) < 1e-5);
    }
  } finally { people.forEach((p, i) => { p.wrap.position.copy(saved[i].pos); p.wrap.rotation.y = saved[i].yaw; p.roam = saved[i].roam; }); }
  return checks;
}
