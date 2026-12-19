// Yard things: the furniture's own shapes and sizes, and the footprints walked round (FURN). Taken out of dyn.html
// as it was (2026-11-05, roadmap 77: split only, nothing changed) -- the house and its walls are to hook in here.
// dyn.html still places them, seats people in them and fills FURN; this file only makes them. (The house and the yard: yard_world.js.)
import * as THREE from './three/three.module.js';

// Seat frames are children of movable furniture. Their origin is the standing point in front.
export function makePropSeat(object, rect, facing, top, offset = 0) {
  const [x0, z0, x1, z1] = rect, [fx, fz] = facing, depth = fx ? (x1 - x0) / 2 : (z1 - z0) / 2;
  const seat = new THREE.Object3D(); seat.rotation.y = Math.atan2(-fx, -fz);
  seat.position.set(fx * (depth + 7) - fz * offset, 0, fz * (depth + 7) + fx * offset);
  object.add(seat); object.updateMatrixWorld(true);
  const hip = new THREE.Vector3(fx * (depth - 5) - fz * offset, top, fz * (depth - 5) + fx * offset);
  seat.userData.sit = seat.worldToLocal(object.localToWorld(hip));
  const corners = [[x0, z0], [x0, z1], [x1, z0], [x1, z1]].map(([x, z]) =>
    seat.worldToLocal(object.localToWorld(new THREE.Vector3(x, 0, z))));
  const mn = new THREE.Vector3(Math.min(...corners.map(p => p.x)), 0, Math.min(...corners.map(p => p.z)));
  const mx = new THREE.Vector3(Math.max(...corners.map(p => p.x)), top, Math.max(...corners.map(p => p.z)));
  seat.userData.boxes = [[mn, mx]]; seat.userData.prop = object; return seat;
}
// ---- (11-05, user: "the chair" -- step 4, smart objects) a chair is a thing that says how it is used: where one sits (the
// middle of its seat, on top), and which parts are solid (seat, back). A motion that sits says 坐到: '椅子' and her hips
// come down onto that seat, wherever and however high it is; nothing is written for one chair. On this test page a chair
// appears behind her when she sits down, and goes when she has stood up again. Her soft parts keep out of its solid
// parts; it never keeps out of them (the tail included).
const CHAIR = { seatTop: 12.5, w: 9.5, d: 8.0, seatT: 1.2, backH: 13, backT: 1.0, behind: 4.6 };
function makeChair() {
  const g = new THREE.Group(), wood = new THREE.MeshStandardMaterial({ color: '#8a6347', roughness: 0.9 }), cush = new THREE.MeshStandardMaterial({ color: '#c7a07a', roughness: 0.95 });
  const C = CHAIR, z0 = C.behind, box = (w, h, d, x, y, z, m) => { const b = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), m); b.position.set(x, y, z); g.add(b); };
  const legH = C.seatTop - C.seatT;
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) box(0.9, legH, 0.9, sx * (C.w / 2 - 0.6), legH / 2, z0 + sz * (C.d / 2 - 0.6), wood);   // (legs)
  box(C.w, C.seatT * 0.6, C.d, 0, legH + C.seatT * 0.3, z0, wood);                                                                // (seat)
  box(C.w - 0.6, C.seatT * 0.45, C.d - 0.6, 0, legH + C.seatT * 0.6 + C.seatT * 0.2, z0, cush);                                   // (cushion)
  for (const sx of [-1, 1]) box(0.9, C.backH, 0.9, sx * (C.w / 2 - 0.6), C.seatTop + C.backH / 2, z0 + C.d / 2 - 0.6, wood);      // (back posts)
  box(C.w, C.backH * 0.45, C.backT, 0, C.seatTop + C.backH * 0.62, z0 + C.d / 2 - 0.5, wood);                                    // (back rest)
  box(C.w, 0.8, C.backT, 0, C.seatTop + C.backH - 0.4, z0 + C.d / 2 - 0.5, wood);
  g.userData.sit = new THREE.Vector3(0, C.seatTop, z0 - 0.4);                                                                     // (where her hips go, on top)
  // (its seat box starts just above the floor: a chair stands on legs, so a hem under it may lie on the floor there --
  //  unlike a sofa, which is solid down to the floor; see the push)
  g.userData.boxes = [[new THREE.Vector3(-C.w / 2, 0.3, z0 - C.d / 2), new THREE.Vector3(C.w / 2, C.seatTop, z0 + C.d / 2)],         // (solid: seat, and below)
                      [new THREE.Vector3(-C.w / 2, C.seatTop, z0 + C.d / 2 - 1.0), new THREE.Vector3(C.w / 2, C.seatTop + C.backH, z0 + C.d / 2)]];   // (back)
  return g;
}

// (the furniture says where its things are and where one stands to reach them; nothing is written for one shelf)
const SHELF = { w: 32, d: 6, h: 42, planks: [0.6, 16, 26, 36], z: -8 }, TABLE = { w: 16, d: 8, top: 21, z: 16 };   // (round 2: a table at 15 was knee-high for them -- her hand stopped 8 above the book)
const REACH_D = 9, FURN = [];            // (how far in front of a thing's handle she stands; the furniture's footprints, walked round)
function makeShelf() {
  const g = new THREE.Group(), wood = new THREE.MeshStandardMaterial({ color: '#6e4e36', roughness: 0.9 }), S = SHELF;
  const box = (w, h, d, x, y, z) => { const b = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), wood); b.position.set(x, y, z); g.add(b); };
  for (const sx of [-1, 1]) box(1, S.h, S.d, sx * (S.w / 2 - 0.5), S.h / 2, 0);                           // (sides)
  box(S.w, S.h, 0.6, 0, S.h / 2, -S.d / 2 + 0.3);                                                       // (back)
  for (const y of S.planks) box(S.w, 1.2, S.d, 0, y, 0);                                               // (shelves)
  box(S.w, 1.2, S.d, 0, S.h, 0);
  return g;
}
function makeTable() {
  const g = new THREE.Group(), wood = new THREE.MeshStandardMaterial({ color: '#8a6347', roughness: 0.9 }), T = TABLE;
  const box = (w, h, d, x, y, z) => { const b = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), wood); b.position.set(x, y, z); g.add(b); };
  box(T.w, 1.2, T.d, 0, T.top - 0.6, 0);
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) box(1, T.top - 1.2, 1, sx * (T.w / 2 - 0.8), (T.top - 1.2) / 2, sz * (T.d / 2 - 0.8));
  return g;
}

const FLOWER_COLORS = ['#e8556b', '#f2c14e', '#f7f3ea', '#b07ad9', '#ff8f5a', '#6fa8ff', '#f59ac4'];
function makeFlower(color) {
  const g = new THREE.Group(), stem = new THREE.MeshStandardMaterial({ color: '#4f8a3c', roughness: 0.9 }), pet = new THREE.MeshStandardMaterial({ color, roughness: 0.8 }),
        mid = new THREE.MeshStandardMaterial({ color: '#f5d24a', roughness: 0.8 });
  const box = (w, h, d, x, y, z, m, rz = 0) => { const b = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), m); b.position.set(x, y, z); b.rotation.z = rz; g.add(b); };
  box(0.3, 8, 0.3, 0, 4, 0, stem);                                              // (stem: its foot at the origin, standing up +y)
  box(1.2, 0.2, 0.6, 0.5, 3.4, 0, stem, 0.5);                                   // (a leaf)
  for (const [x, z] of [[0.8, 0], [-0.8, 0], [0, 0.8], [0, -0.8], [0.55, 0.55], [-0.55, -0.55]]) box(0.9, 0.35, 0.9, x, 8.1, z, pet);   // (petals)
  box(0.7, 0.5, 0.7, 0, 8.25, 0, mid);                                          // (the middle)
  return g;
}
// (the house and the yard: yard_world.js -- the grey box that was here was dropped, 2026-11-06: user, "start again")
export { CHAIR, makeChair, SHELF, TABLE, REACH_D, FURN, makeShelf, makeTable, FLOWER_COLORS, makeFlower };
