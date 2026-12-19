// The yard, made again from 说明\院子参考图.webp (2026-11-06, user: "the grey box is no good -- start again, not patched").
// Laid out and sized from the bodies (measured: see 院子尺寸表.md), not round the old test furniture.
//
// How it is made: everything that stands still is small blocks in a few grids (0.5, 1, 2 and 4 units a block), meshed once
// (only the faces that show). Dusk opens first; background work prepares the shared three-time mesh. Switching time only
// selects cached colours and sky. Fixed lamps stay baked; nearby movable lamps add live in the same draw. Spatial tiles
// let furniture changes replace only nearby meshes. The people use the existing live sun and hemisphere lights.
// What stands on the floor says so in FURN (walked round), as the furniture always did.
//
// Units stay in body units for motions and collisions. Ground to Oface's top in the bind pose is 46.96566 units = 1.6 m,
// excluding hair, ahoge and horns. Multiply a length by WORLD.metersPerUnit for metres (see 院子尺寸表.md).
import * as THREE from './three/three.module.js';
import { writeGeometry, readGeometry } from './yard_cache.js';
import { makeYardProps, ROOM_DEFAULTS } from './yard_props.js';
import { makeDynamicLights } from './yard_lighting.js';
import { ROOM_COLORS } from './yard_room_things.js';
import { makeRooms, fixtureMatrix, bindRoomFixtures, roomPalette, ROOMS } from './yard_rooms.js';
import { drawRoomSurfaces } from './room_appearance.js';

// ---- the layout (x right, z toward the camera, y up; the middle of the lawn -- where the people stand -- is 0,0)
// (30 x 15 m inside the fence; round the 0.75 m ground border outward to the two-unit lawn grid)
const metersPerUnit = 1.6 / 46.96566, groundX = Math.ceil(15.75 / metersPerUnit / 2) * 2, groundZ = Math.ceil(8.25 / metersPerUnit / 2) * 2;
export const WORLD = {
  metersPerUnit,
  ground: { x0: -groundX, x1: groundX, z0: -Math.ceil(11.25 / metersPerUnit / 2) * 2, z1: groundZ, // (the top of the hill the yard is on; it drops away all round)
    // (2026-11-08: the back fence 1.5 m further north. Behind the house -- west of its east wall, north of its back wall
    //  -- the hill's edge is the wall itself, so the balconies hang over the slope; east of it the 0.75 m border as elsewhere)
    notch: { x1: Math.ceil(4.2 / metersPerUnit / 2) * 2, z0: -10.5 / metersPerUnit } },
  // (the house: a hall with its gable to the front, open at the front -- as in the picture; eaves 64: ~50 tall, horns and
  //  wings above that, and room to lift someone. Its floor 0.4 above the grass.)
  // (step 4, Claude, as on the plan concept and 院子尺寸表.md's 30x15 section -- metres here, units below: an L-shaped
  //  house. The north wing along the back: a hall at its west end and three rooms, 3 x 3 m clear each (wardrobe, computer
  //  room, rest room), their doors south onto the gallery -- the covered walk along their fronts, the pictures hung on
  //  their front wall, posts on its south side, open to the lawn. The west wing: the open living room, a porch in front
  //  of it. Walls 0.2 m, eaves 2.8 m, ridges 4.2 m, the floor 0.4 units above the grass. The hall opens into the living
  //  room; the gallery's west end runs into the living room, its east end is open)
  // (2026-11-07, user, with the plan and the view again: "the house as on the drawings". Redone round them: the three
  //  rooms' back wall on the north fence line, a 2 m gallery down the west fence with the pictures on its west wall, the
  //  covered gallery along the rooms' fronts, a wisteria pergola south of it, then the open living room -- posts and a
  //  roof, no walls -- and east of it a wooden porch with steps down to the lawn. The back gate just east of the rooms.
  //  All of it on one floor 0.46 m up, steps down where the plan has ways out; the rest of its edge is a plinth.
  //  x0..x1, z0..z1: the north wing's outer walls (the rooms and the west gallery's north end))
  // (2026-11-07, round 2, user: "the stone plinth shows along the gallery; the living room's gable and the gallery look
  //  stuck together; one sees the lawn from the gallery and cannot get down. Design it yourself -- a home one wants to
  //  walk into and sit down in." Claude's own: two wings in an L under one slate roof of one pitch, meeting in a valley.
  //  The west wing -- the picture gallery along the west wall and the living room open east beside it -- under one ridge
  //  running north-south, its gable to the front gate; the north wing the three rooms and their covered gallery. In the
  //  L's inner corner, before the living room, a low wooden terrace under the wisteria: the step between the house and
  //  the lawn. The floor 0.32 m up; wherever a floor's edge faces out a 0.15 m tread runs its whole length (the terrace
  //  is one, a broad one), so one can walk off anywhere one looks out -- no plinth left showing.)
  // (2026-11-08, user, with the second plan (说明\新房平面图_草案.svg): "the north row taken down and laid out again --
  //  one room each, all the same size; the nook kept as a common corner, no separate rest room; balconies out from the
  //  north wall over the slope; the north fence moved only for the rooms' depth". Four rooms 4.0 x 4.5 m clear in one
  //  row, their doors south onto the covered gallery, now 7.2 m longer to the east. The back wall on the new fence line,
  //  1.5 m further north; in it, per room, clear glass either side of a door out to the room's own balcony. Doors, front
  //  and back, 1.4 m clear (Codex: two holding hands take 0.91 m with their radii; one carried, more). The west wing as it was)
  // (2026-11-15: deepen all four rooms northward by 1.5 m to 4 x 6 m; keep the south wall and public rooms fixed.)
  house: (() => { const u = (v) => v / metersPerUnit;
    const rooms = [[-12.6, -8.6], [-8.4, -4.4], [-4.2, -0.2], [0.0, 4.0]], doorW = 1.4, z0 = -10.5, T = 0.2;
    // (the back wall per room: glass, the balcony door in the middle, glass; a 0.12 m frame each side of each pane)
    const backDoors = rooms.map(([a, b]) => (a + b) / 2);
    const backGlass = rooms.flatMap(([a, b], n) => [[a + 0.12, backDoors[n] - doorW / 2 - 0.12], [backDoors[n] + doorW / 2 + 0.12, b - 0.12]]);
    return { x0: u(-15), x1: u(4.2), z0: u(z0), z1: u(-4.1), wall: u(T), eave: u(3.05), floor: 9.4, low: 4.4,   // (9.4 units = 0.32 m, 4.4 = 0.15 m: the terrace and the treads; on the 1-unit grid)
      rooms: rooms.map(r => r.map(u)),   // (clear x spans, 4.0 x 6.0 m each, west to east)
      // (the doors not all in the middle -- the user's "public toilet": the first at its west side, a window beside it;
      //  the second in the middle, a picture each side; the third at its east side, a window beside it; the fourth in the
      //  middle, a picture each side. Set back 0.45 m into the rooms, a deep frame round them)
      doors: [u(-11.6), u(-6.4), u(-1.2), u(2.0)], doorW: u(doorW), doorH: u(2.3), doorIn: u(0.45), frontWins: [-9.6, -3.0],
      // (the back wall's openings, along x: the balcony doors (as wide as the front doors) and the clear glass. Glass lets
      //  light and sight through and stops sound; the east window of the fourth room, along z, the same)
      backDoors: backDoors.map(u), backGlass: backGlass.map(r => r.map(u)), eastGlass: [[-7.6, -5.8]].map(r => r.map(u)),
      // (each room's balcony: out 1.5 m from the back wall over the slope, the floor's height, 0.1 m in from the room's
      //  sides; a 1.1 m rail on its outer side and both ends)
      balcony: { depth: u(1.5), inset: u(0.1), rail: u(1.1) },
      west: { x0: u(-15), x1: u(-12.6), z1: u(4.6) },   // (the west wing: the picture gallery 2 m clear from its west wall to its posts, open at its south end)
      gallery: { x0: u(-12.6), x1: u(4.2), z0: u(-4.1), z1: u(-2.1) },
      living: { x0: u(-12.6), x1: u(-8.4), z0: u(-2.1), z1: u(4.6) },
      pergola: { x0: u(-8.4), x1: u(-5.6), z0: u(-2.1), z1: u(4.6) },   // (the wisteria terrace, a step below the living room)
      // (the floor's pieces, and what is a step down from them -- x0, z0, x1, z1, its top: the terrace; the tread along
      //  the covered gallery's open front and round its east end; the tread along the west wing's south end)
      floors: [[-15, z0, 4.2, -2.1], [-15, -2.1, -8.4, 4.6]].map(r => r.map(u)),
      steps: [[-8.4, -2.1, -5.6, 4.6], [-5.6, -2.1, 4.6, -1.7], [4.2, -4.1, 4.6, -2.1], [-14.75, 4.6, -8.0, 5.0]].map(([a, b, c, d]) => ({ x0: u(a), z0: u(b), x1: u(c), z1: u(d), y: 4.4 })) }; })(),
  // (2026-11-08: the big tree stood where the fourth room is; moved east of the house by the new back gate, its trunk
  //  2.4 m off the east wall. Its crown is cut back on the house's side -- see makeTree)
  tree: { x: 194, z: -235, trunkR: 16, fork: 56, top: 236 },
  // (step 3, redone by Claude after the user's "it reads as a ditch, not a stream": as on the plan concept -- the waterfall
  //  comes down the rock wall at the back on the right, into a small pool, a winding stream runs south to the main pond in
  //  the front right corner, and the viewing deck stands out over the pond. Metres in 院子尺寸表.md)
  // (round 2, after the user's "the bridge and deck are life size, the water a bonsai": the water takes the east third,
  //  the stream about 2 m wide all the way from the back wall to the pond, the pond two to three times bigger, the fall
  //  3.5 m high down the back wall itself. The bridge was not moved.)
  rockWall: { x0: 8.0 / metersPerUnit, x1: 15.3 / metersPerUnit, z0: -8.8 / metersPerUnit, z1: -6.55 / metersPerUnit },
  basin: { x: 11.1 / metersPerUnit, z: -5.6 / metersPerUnit, rx: 1.75 / metersPerUnit, rz: 1.05 / metersPerUnit },
  // (the stream's middle line, north to south, in metres; it starts in the pool and ends in the pond, and runs north-south
  //  under the bridge)
  //  (round 4: the east end of its east-west reach moved 0.35 m north -- the bank between it and the pond, the way to the
  //  bridge's west end, was 0.6 m. Its west end left as it was: moved, it bent the stream across the stepping stones' end)
  streamPts: [[10.7, -4.9], [9.3, -4.35], [8.15, -3.8], [7.5, -3.15], [7.5, -1.65], [8.45, -0.95], [10.4, -1.15], [11.35, -0.2], [11.45, 0.6], [11.0, 1.5], [10.5, 2.5]],
  pond: { x: 9.1 / metersPerUnit, z: 3.6 / metersPerUnit, rx: 4.5 / metersPerUnit, rz: 2.3 / metersPerUnit },
  waterY: -0.15 / metersPerUnit,
  // (flush stones across the stream where the walk goes over it -- east-west, where the stream runs north-south; six,
  //  now that it is 2 m wide)
  stepping: { x0: 6.34 / metersPerUnit, z0: -2.95 / metersPerUnit, z1: -2.0 / metersPerUnit, depth: 0.32 / metersPerUnit, gap: 0.08 / metersPerUnit, count: 6 },
  // (the viewing deck: flush with the ground, out over the pond. Round 3, as on the plan: its way in is on the bank, in
  //  the north rail -- one comes off the bridge's east end, down a short path of pavers, and onto it; rails all round
  //  but there)
  //  (round 4, user: "off the bridge and straight onto the deck; out over the pond, bigger, room for some to sit and some
  //  to stand": a landing of planks right at the bridge's east end (land: lx0..x1, lz0..z0), open to the east path too,
  //  and from it the deck proper out over the pond, 2.65 x 3.8 m; benches along its south and west rails.
  //  in0..in1: where the landing joins it, no rail)
  //  (2026-11-07, user, having walked it: "it stands against the fence, on the grass -- it should go out over the water,
  //  facing it". Moved west, out from the east bank over the pond -- the water carried on under it -- 3.7 x 3.4 m,
  //  about 12.6 m2; the landing now runs from the bridge's end straight down onto its north-east corner, 1.2 m open)
  deck: { x0: 9.6 / metersPerUnit, x1: 13.3 / metersPerUnit, z0: 1.3 / metersPerUnit, z1: 4.7 / metersPerUnit, rail: 0.9 / metersPerUnit,
    lx0: 12.5 / metersPerUnit, lz0: -0.4 / metersPerUnit, in0: 12.1 / metersPerUnit, in1: 13.3 / metersPerUnit },
  // (round 4: the landing took the pavers' place; one paver left, from it out to the east path; metres)
  //  (2026-11-07: that one paver, alone on the grass off the landing's east end, read as a stone in the way -- gone; the
  //  path from the stepping stones now comes round to the landing instead)
  deckPath: [],
  // (2026-11-07, user: "the stepping stones' last stone is shut in by stones and bushes; a stone stands where the bridge
  //  comes down". Pavers, kept clear of stones, bushes and flowers: from the lawn along the bank to the bridge's west
  //  end, and from the stepping stones' east end across to the east path)
  paths: [[[4.9, 0.45], [6.3, 0.6], [7.7, 0.75], [8.5, 0.78], [9.2, 0.72], [9.9, 0.5], [10.45, 0.3]],   // (down the middle of the bank)
    [[8.75, -2.45], [9.8, -2.6], [11.0, -2.55], [12.2, -2.25], [13.6, -1.95], [13.95, -1.2], [13.75, -0.45], [13.35, -0.1]],
    // (2026-11-07, the new house: the walk round, as on the plan -- from the front gate west along the south fence to the
    //  west gallery's door, past the porch's south steps; and up the house's east side, past the porch's steps and the
    //  covered gallery's east steps, to the back gate)
    [[0, 6.95], [-1.5, 6.45], [-3.2, 6.2], [-5.5, 5.95], [-8, 6.05], [-10.5, 6.0], [-12.6, 5.95], [-13.8, 5.75]],
    // (round 2: round the terrace's east edge and the covered gallery's tread)
    // (2026-11-08, the new house: along the longer gallery's tread, then north between its east wall and the stones to
    //  the new back gate at the house's north-east corner; and from the gallery's east steps to the stepping stones)
    [[-3.2, 6.2], [-3.6, 4.6], [-3.9, 2.2], [-3.75, 0.0], [-3.0, -1.05], [-1.0, -1.3], [1.5, -1.3], [3.8, -1.3], [4.8, -1.75], [4.85, -2.5], [4.8, -4.5], [4.8, -6.5], [4.8, -8.7], [4.8, -10.2]],
    [[4.85, -2.5], [6.3, -2.5]]],
  bridge: { a: [10.5 / metersPerUnit, 0.3 / metersPerUnit], b: [12.5 / metersPerUnit, 0.3 / metersPerUnit], w: 1.2 / metersPerUnit, arch: 0.3 / metersPerUnit, rail: 1 / metersPerUnit },
  fall: { x: 11.1 / metersPerUnit, z: -6.55 / metersPerUnit, w: 1.7 / metersPerUnit, top: 3.5 / metersPerUnit, mid: 1.6 / metersPerUnit },
  // (cherry trees as in Minecraft: a bent trunk, a broad flat-bottomed crown of pink, blossom hanging from its edge; x, z in
  //  metres, which way the trunk leans)
  // (round 3: the one by the bridge's east end stood in the path to the deck -- now west of the bridge, by the stream's
  //  mouth, far enough off that its crown does not hide the bridge from above)
  // (and its trunk, with the heap at 6.85, -0.3, shut the bank between the stream and the pond: the bridge's west end
  //  could not be walked to from the lawn. Moved south-west to the pond's edge, leaving the way open)
  sakura: [[13.15, -4.0, -1], [5.9, -4.7, 1], [6.5, 1.55, -1]],
  // (round 3, the user's circles on the plan: heaps of big round stones with bushes and small trees between them --
  //  both sides of the fall, by the pool, the stream's bends, both ends of the bridge, the pond's south bank. x, z in
  //  metres, how big, and whether a small tree stands in it)
  heaps: [[9.75, -6.3, 1.25, 1], [12.55, -6.35, 1.25, 0], [8.55, -5.35, 1, 1], [12.35, -4.75, 0.85, 0], [6.15, -3.95, 0.9, 0],
    // (round 4: the heap at the stream's bend moved off the way to the bridge, the one at its west end out onto the pond's
    //  edge, the one by the old pavers gone under the deck)
    // (2026-11-07: the one beside the stones' path moved north off it, the one by the old deck's way in gone under the new deck)
    [6.55, -1.05, 0.8, 1], [10.2, -3.55, 0.8, 1], [12.75, -1.05, 1, 1],
    [12.95, 5.35, 0.8, 1], [10.6, 5.5, 0.85, 0], [8.4, 5.55, 0.9, 0], [5.65, 5.0, 0.9, 1], [5.4, 3.3, 0.8, 0]],
  // (2026-11-07, user: "the two old loungers and the parasol by the west fence -- gone; two loungers on the deck, as on
  //  the plan". The parasol is gone; the loungers: in makePond, on the deck)
  // (2026-11-15: back on the extended rooms' north wall; the back gate stays at the north-east corner, 1.2 m wide.)
  fence: { front: 7.5 / metersPerUnit, right: 15 / metersPerUnit, back: -10.5 / metersPerUnit, x0: -15 / metersPerUnit, gate: [4.2 / metersPerUnit, 5.4 / metersPerUnit] },
  // (low, on the right and a little behind: shadows fall to the front left. Second part: turned more to the side -- from
  //  right behind, every face toward the camera was in shade; in the picture the fronts are lit gold)
  sun: new THREE.Vector3(0.5, 0.52, -0.62).normalize(),   // (round 2: at 0.62/-0.42 the trunk's shadow lay right across the parasol)
  // (where the photo will hang: the back wall's inner face, in the hall)
  // (step 4: in the hall at the north wing's west end, on its back wall)
  // (2026-11-07: the hall is now the west gallery's north end -- a reading corner; the photo on its north wall)
  // (2026-11-08: the corner is the common corner now, as deep as the rooms; the photo stays on its north wall)
  photoWall: { center: new THREE.Vector3(-13.8 / metersPerUnit, 9.4 + 1.45 / metersPerUnit, -10.3 / metersPerUnit + 0.4), w: 26, h: 18, normal: new THREE.Vector3(0, 0, 1) },
  // (the camera as in the picture)
  refCam: { pos: new THREE.Vector3(60, 165, 290), look: new THREE.Vector3(-90, 20, -50), fov: 52 },   // (step 4: turned to the new house and the lawn)   // (second part: higher and wider, the pond and the fence in the picture too)
};

// Fixed times only; the dusk values preserve the existing reference lighting.
export const WORLD_TIMES = {
  noon: { label: '正午', dir: new THREE.Vector3(0.15, 1, -0.2).normalize(), amb: [0.65, 0.72, 0.85], sun: [1.65, 1.6, 1.42],
    sky: ['#fff8df', '#b9dff4', '#78b7e4', '#4c87ca', '#d4e8ee'], fog: '#c5deea', hemi: '#e0efff', ground: '#9b9470', intensity: 1.7, direct: '#fff3dc', power: 2.2 },
  dusk: { label: '黄昏', dir: WORLD.sun.clone(), amb: [0.44, 0.35, 0.47], sun: [2.0, 1.36, 0.58],
    sky: ['#ffd49a', '#f6a9a0', '#c9a6d6', '#8f93c9', '#f4c8c0'], fog: '#efb6a6', hemi: '#ffd9c4', ground: '#8a7058', intensity: 1.5, direct: '#ffc896', power: 2.0 },
  night: { label: '夜', dir: new THREE.Vector3(-0.35, 0.8, -0.4).normalize(), amb: [0.075, 0.105, 0.2], sun: [0, 0, 0],
    sky: ['#26334f', '#1b2945', '#101b36', '#080e20', '#162138'], fog: '#17233a', hemi: '#809bcf', ground: '#302c35', intensity: 0.35, direct: '#9bb7ef', power: 0 },
};

// ---- colours: a name, its colour, how much each block may differ from the next
const PAL = [null], PIDX = {};
function pal(name, hex, jit = 0.06, o = {}) { const c = new THREE.Color(hex); PIDX[name] = PAL.length; PAL.push(Object.assign({ r: c.r, g: c.g, b: c.b, jit, cast: true }, o)); return PAL.length - 1; }
const C = {
  grass: pal('grass', '#8ca73c', 0.07), grass2: pal('grass2', '#a5bb46', 0.07), grass3: pal('grass3', '#76973a', 0.07), dirt: pal('dirt', '#7b5a3c', 0.08),
  stone: pal('stone', '#a7a39b', 0.07), stone2: pal('stone2', '#8f8b86', 0.07), stoneD: pal('stoneD', '#6f6c6a', 0.06), moss: pal('moss', '#6d8a3e', 0.08),
  plank: pal('plank', '#b07a4b', 0.05), plank2: pal('plank2', '#9c6a40', 0.05), plankD: pal('plankD', '#6b452a', 0.04),
  timber: pal('timber', '#6e4a2e', 0.04), timberD: pal('timberD', '#563823', 0.04), plaster: pal('plaster', '#efe2c6', 0.025), plaster2: pal('plaster2', '#e6d6b6', 0.025),
  plasterW: pal('plasterW', '#fbf6ec', 0.012),   // (2026-11-07: the house's walls white and even -- patches of two creams read as holes)
  roof: pal('roof', '#4b4d5c', 0.06), roof2: pal('roof2', '#3e404e', 0.06), roofL: pal('roofL', '#5d5f6e', 0.05),
  bark: pal('bark', '#6b4a2f', 0.08), bark2: pal('bark2', '#583b25', 0.08), barkL: pal('barkL', '#83603f', 0.07),
  // (second part: the leaves cast no shadow -- the crown's shade greyed the parasol and the loungers; in the picture they are gold)
  leaf: pal('leaf', '#7fa83a', 0.09, { dapple: 0.72, leaf: 1, cast: false }), leaf2: pal('leaf2', '#a6c944', 0.08, { dapple: 0.72, leaf: 1, cast: false }), leaf3: pal('leaf3', '#567d2f', 0.08, { dapple: 0.72, leaf: 1, cast: false }), leafY: pal('leafY', '#d0e05e', 0.07, { dapple: 0.72, leaf: 1, cast: false }),
  rockF: pal('rockF', '#948890', 0.08), rockF2: pal('rockF2', '#786d76', 0.08),
  wist: pal('wist', '#a88ad8', 0.08, { cast: false }), wist2: pal('wist2', '#c3a8ec', 0.07, { cast: false }), wist3: pal('wist3', '#8a6cc4', 0.07, { cast: false }), vine: pal('vine', '#6c9a3a', 0.08, { cast: false }),
  // (2026-11-07, light: the glass brighter -- warm yellow, not white -- and the windows lit from inside)
  lamp: pal('lamp', '#ffd27e', 0.03, { glow: 1.3, cast: false }), lampW: pal('lampW', '#ffe6b0', 0.02, { glow: 1.35, cast: false }), bulb: pal('bulb', '#ffdc8c', 0.02, { glow: 1.45, cast: false }),
  window: pal('window', '#ffc46c', 0.04, { glow: 1.22 }), iron: pal('iron', '#3a3330', 0.03),
  tuft: pal('tuft', '#8fbd45', 0.1, { cast: false }), tuft2: pal('tuft2', '#6e9e35', 0.1, { cast: false }), tuftY: pal('tuftY', '#b3cf55', 0.08, { cast: false }),
  rockP: pal('rockP', '#b8aaa4', 0.07), rockD: pal('rockD', '#8d817f', 0.07), pine: pal('pine', '#4f7a3a', 0.08), pine2: pal('pine2', '#3f6a33', 0.08),
  cloud: pal('cloud', '#fff1ec', 0.03), cloud2: pal('cloud2', '#f7dcd8', 0.03),
  // (second part: the pond, the waterfall, the bridge, the parasol, the fence, flowers, the things in the house)
  water: pal('water', '#3f7898', 0.05, { glow: 0.95 }), waterL: pal('waterL', '#6fa6c0', 0.05, { glow: 1.0 }), waterP: pal('waterP', '#d99aac', 0.05, { glow: 1.0 }), waterG: pal('waterG', '#f2c08a', 0.04, { glow: 1.05 }),
  foam: pal('foam', '#eef5f8', 0.03, { glow: 1.1, cast: false }), fall: pal('fall', '#a9d3e6', 0.06, { glow: 1.05, cast: false }), mud: pal('mud', '#4a5a4a', 0.06),
  lily: pal('lily', '#5c9a3a', 0.07, { cast: false }), lotus: pal('lotus', '#f4a2c4', 0.04, { cast: false }), lotusW: pal('lotusW', '#fbe3ee', 0.03, { cast: false }),
  blos: pal('blos', '#f2b3c9', 0.07, { cast: false }), blos2: pal('blos2', '#e48fb0', 0.07, { cast: false }), blosW: pal('blosW', '#fbe1ea', 0.04, { cast: false }), fern: pal('fern', '#4f8a34', 0.09, { cast: false }),
  fence: pal('fence', '#8a5a35', 0.05), fenceD: pal('fenceD', '#6b4426', 0.04),
  umbW: pal('umbW', '#f4efe6', 0.02, { cast: false }), umbB: pal('umbB', '#7d83c8', 0.03, { cast: false }),   // (no shade under it: the loungers stay gold, as in the picture)
  cream: pal('cream', '#efe3cc', 0.025), cream2: pal('cream2', '#e3d3b8', 0.025), pillow: pal('pillow', '#b39ad8', 0.04),
  rug: pal('rug', '#c98a72', 0.04), rug2: pal('rug2', '#ead0a8', 0.03), china: pal('china', '#f6f2ea', 0.02), tea: pal('tea', '#d9893f', 0.04),
  bk1: pal('bk1', '#9a3b34', 0.05), bk2: pal('bk2', '#3c5c8a', 0.05), bk3: pal('bk3', '#4d7a42', 0.05), bk4: pal('bk4', '#b08a3a', 0.05), bk5: pal('bk5', '#6a4a8a', 0.05),
  hyd1: pal('hyd1', '#9b8fe0', 0.07, { cast: false }), hyd2: pal('hyd2', '#7fa0ea', 0.07, { cast: false }), hyd3: pal('hyd3', '#dba6d6', 0.07, { cast: false }), hyd4: pal('hyd4', '#c4b8f2', 0.06, { cast: false }),
  flR: pal('flR', '#f07a8a', 0.06, { cast: false }), flY: pal('flY', '#f5d35a', 0.05, { cast: false }), flW: pal('flW', '#f7f1e8', 0.03, { cast: false }), flO: pal('flO', '#f2a24a', 0.05, { cast: false }),
  bush: pal('bush', '#5f8f36', 0.08, { cast: false }), bush2: pal('bush2', '#7aa83e', 0.08, { cast: false }), pot: pal('pot', '#b5653f', 0.05),
  // (2026-11-09, user: "the balconies' floors in checks". Their rails' slats are 1 unit wide, 3 apart -- in the 2-unit
  //  light map every other cell, so each floor block's sun and sky rays hit or slipped through by chance: light and dark
  //  blocks in no order. The balcony rails, as timber, cast nothing; their shade on the boards was only that noise)
  railT: pal('railT', '#6e4a2e', 0.04, { cast: false }), railD: pal('railD', '#563823', 0.04, { cast: false }),
};

// (2026-11-08: the rooms' own inner walls -- see the liner in makeHouse and paintLinens in buildWorld. The blocks are
//  white and carry their room in the `room` field; that room's colour is multiplied into the baked light at run time,
//  so one room can be painted without rebuilding the house or touching the shared walls. 1-4 the wall, 5-8 the dado.)
const LINEN = [null], LINEN_DADO = [null];
for (let n = 1; n <= 4; n++) {
  C['linen' + n] = pal('linen' + n, '#ffffff', 0.012, { room: n }); LINEN.push(C['linen' + n]);
  C['linenDado' + n] = pal('linenDado' + n, '#ffffff', 0.012, { room: n + 4 }); LINEN_DADO.push(C['linenDado' + n]);
}

// Separate vegetation colours from the same colours used in paintings and the cherry crown.
const STILL_COLORS = C;
function swayColors(base = 0.4, rise = 6, names = ['leaf', 'leaf2', 'leaf3', 'leafY', 'tuft', 'tuft2', 'tuftY', 'fern', 'vine', 'bush', 'bush2', 'hyd1', 'hyd2', 'hyd3', 'hyd4', 'flR', 'flY', 'flW', 'flO', 'blos', 'blos2', 'blosW']) {
  const colors = { ...C };
  for (const name of names) { colors[name] = PAL.length; PAL.push({ ...PAL[C[name]], sway: { base, rise } }); }
  return colors;
}
const SWAY_COLORS = swayColors();
const POT_COLORS = new Map([4.5, WORLD.house.low + 5, WORLD.house.floor + 5].map(base =>
  [base, swayColors(base, 6, ['bush2', 'flR', 'flY', 'hyd3', 'flW', 'blos', 'hyd1'])]));
// (2026-11-07, user: the hanging cherry strands and wisteria may move too. They hang: a negative rise makes the weight grow
//  downward from where they hang, so the joint stays put and the tip swings. Cached, so a rebuild adds no colours.)
const HANG_COLORS = new Map();
function hangColors(top, drop, names) {
  const key = `${top}/${drop}/${names}`;
  if (!HANG_COLORS.has(key)) HANG_COLORS.set(key, swayColors(top, -drop, names));
  return HANG_COLORS.get(key);
}

function swayMaterial() {
  const mat = new THREE.MeshBasicMaterial({ vertexColors: true, fog: false });
  const time = { value: 0 }, blend = { value: 0 };
  mat.defaultAttributeValues = { yardNextColor: [0, 0, 0] };
  mat.onBeforeCompile = shader => {
    shader.uniforms.yardWindTime = time;
    shader.uniforms.yardTimeBlend = blend;
    shader.vertexShader = 'attribute float sway; attribute vec3 yardNextColor;\nuniform float yardWindTime; uniform float yardTimeBlend;\n' + shader.vertexShader;
    shader.vertexShader = shader.vertexShader.replace('#include <color_vertex>', '#include <color_vertex>\nvColor.rgb = mix(vColor.rgb, yardNextColor, yardTimeBlend);');
    shader.vertexShader = shader.vertexShader.replace('#include <begin_vertex>', `#include <begin_vertex>
      if (sway > 0.0) {
        float phase = position.x * 0.055 + position.z * 0.043;
        float wave = sin(yardWindTime * 1.25 + phase) * 0.7 + sin(yardWindTime * 2.1 + phase * 1.7) * 0.3;
        transformed.x += sway * wave;
        transformed.z += sway * sin(yardWindTime * 1.05 + phase + 0.8) * 0.35;
      }`);
  };
  mat.customProgramCacheKey = () => 'yard-sway-time';
  mat.userData.windTime = time;
  mat.userData.timeBlend = blend;
  return mat;
}

// ---- a grid of blocks, s units each, its floor at oy; kept in 16-cube chunks, only where there is something
export function createFurnitureGrids() { return { G1: new Grid(1, -0.6), G05: new Grid(0.5, 0) }; }
export function furniturePreviewPalette() {
  return { ...Object.fromEntries(Object.entries(C).map(([name, id]) => {
    const p = PAL[id]; return [name, ['#' + new THREE.Color(p.r, p.g, p.b).getHexString(), p.jit]];
  })), ...ROOM_COLORS };
}
class Grid {
  constructor(s, oy = 0) { this.s = s; this.oy = oy; this.ch = new Map(); }
  static key(cx, cy, cz) { return ((cx + 2048) * 4096 + (cy + 2048)) * 4096 + (cz + 2048); }
  set(i, j, k, c) { if (this.target) return this.target.set(i, j, k, c); const K = Grid.key(i >> 4, j >> 4, k >> 4); let a = this.ch.get(K); if (!a) { if (!c) return; a = new Uint8Array(4096); this.ch.set(K, a); } a[((i & 15) << 8) | ((j & 15) << 4) | (k & 15)] = c; }
  get(i, j, k) { const a = this.ch.get(Grid.key(i >> 4, j >> 4, k >> 4)); return a ? a[((i & 15) << 8) | ((j & 15) << 4) | (k & 15)] : 0; }
  // (the cells whose middles are in [a, b) along one axis)
  r(a, b, o = 0) { const s = this.s; return [Math.ceil((a - o) / s - 0.5), Math.ceil((b - o) / s - 0.5) - 1]; }
  // (fill a box, in world units; c is a colour or fn(x, y, z, i, j, k) -> colour or 0)
  box(...args) { for (const step of this.boxSteps(...args)) { /* Drain small synchronous recipes. */ } }
  *boxSteps(x0, y0, z0, x1, y1, z1, c) {
    const s = this.s, [i0, i1] = this.r(Math.min(x0, x1), Math.max(x0, x1)), [j0, j1] = this.r(Math.min(y0, y1), Math.max(y0, y1), this.oy), [k0, k1] = this.r(Math.min(z0, z1), Math.max(z0, z1));
    const f = typeof c === 'function'; let count = 0;
    for (let i = i0; i <= i1; i++) for (let j = j0; j <= j1; j++) for (let k = k0; k <= k1; k++) {
      if (++count % 256 === 0) yield;
      const v = f ? c((i + 0.5) * s, this.oy + (j + 0.5) * s, (k + 0.5) * s, i, j, k) : c; if (v) this.set(i, j, k, v); }
  }
  // (fill what a test says is inside, within a box)
  fill(x0, y0, z0, x1, y1, z1, inside, c) { this.box(x0, y0, z0, x1, y1, z1, (x, y, z, i, j, k) => inside(x, y, z) ? (typeof c === 'function' ? c(x, y, z, i, j, k) : c) : 0); }
  *fillSteps(x0, y0, z0, x1, y1, z1, inside, c) {
    yield* this.boxSteps(x0, y0, z0, x1, y1, z1, (x, y, z, i, j, k) => inside(x, y, z) ? (typeof c === 'function' ? c(x, y, z, i, j, k) : c) : 0);
  }
  // (a thick straight piece from a to b, radius ra at a and rb at b -- branches, rails, beams)
  line(a, b, ra, rb, c) {
    const lo = [0, 1, 2].map(n => Math.min(a[n], b[n]) - Math.max(ra, rb) - this.s), hi = [0, 1, 2].map(n => Math.max(a[n], b[n]) + Math.max(ra, rb) + this.s);
    const d = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], L2 = d[0] * d[0] + d[1] * d[1] + d[2] * d[2] || 1;
    this.fill(lo[0], lo[1], lo[2], hi[0], hi[1], hi[2], (x, y, z) => { let t = ((x - a[0]) * d[0] + (y - a[1]) * d[1] + (z - a[2]) * d[2]) / L2; t = Math.max(0, Math.min(1, t));
      const px = a[0] + d[0] * t - x, py = a[1] + d[1] * t - y, pz = a[2] + d[2] * t - z, r = ra + (rb - ra) * t; return px * px + py * py + pz * pz <= r * r; }, c);
  }
  *cells() { for (const [K, a] of this.ch) { const cz = K % 4096 - 2048, cy = Math.floor(K / 4096) % 4096 - 2048, cx = Math.floor(K / 16777216) - 2048;
    for (let n = 0; n < 4096; n++) if (a[n]) yield [(cx << 4) | (n >> 8), (cy << 4) | ((n >> 4) & 15), (cz << 4) | (n & 15), a[n]]; } }
  each(fn) { for (const [K, a] of this.ch) { const cz = K % 4096 - 2048, cy = Math.floor(K / 4096) % 4096 - 2048, cx = Math.floor(K / 16777216) - 2048;
    for (let n = 0; n < 4096; n++) if (a[n]) fn((cx << 4) | (n >> 8), (cy << 4) | ((n >> 4) & 15), (cz << 4) | (n & 15), a[n]); } }
}

// ---- small helpers: a hash per block (the same every time), a smooth noise
const hash = (i, j, k, s = 0) => { let h = (i * 374761393 + j * 668265263 + k * 2147483647 + s * 1274126177) | 0; h = Math.imul(h ^ (h >>> 13), 1274126177); h ^= h >>> 16; return (h >>> 0) / 4294967296; };
function noise2(x, z, s = 0) { const xi = Math.floor(x), zi = Math.floor(z), fx = x - xi, fz = z - zi, u = fx * fx * (3 - 2 * fx), v = fz * fz * (3 - 2 * fz);
  const a = hash(xi, 0, zi, s), b = hash(xi + 1, 0, zi, s), c = hash(xi, 0, zi + 1, s), d = hash(xi + 1, 0, zi + 1, s); return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v; }
const fbm = (x, z, s = 0) => noise2(x, z, s) * 0.55 + noise2(x * 2.1, z * 2.1, s + 7) * 0.3 + noise2(x * 4.3, z * 4.3, s + 13) * 0.15;
const pick = (h, ...cs) => cs[Math.min(cs.length - 1, Math.floor(h * cs.length))];

// ======== the pieces ========
// (slightly uneven ovals, bounded by their radii so the bank stones stay inside the agreed envelopes)
const poolQ = (P, x, z) => { const a = Math.atan2(z - P.z, x - P.x); return (((x - P.x) / P.rx) ** 2 + ((z - P.z) / P.rz) ** 2) / (0.94 + 0.06 * Math.sin(a * 3 + 1)); };
// (the pond's bank more broken than the pool's: bays and points, still inside its radii)
const pondQ = (W, x, z) => { const P = W.pond, a = Math.atan2(z - P.z, x - P.x);
  return (((x - P.x) / P.rx) ** 2 + ((z - P.z) / P.rz) ** 2) / (0.84 + 0.09 * Math.sin(a * 3 + 1) + 0.07 * Math.sin(a * 5 + 2.3)); };
// (the stream: its middle line smoothed through streamPts (Catmull-Rom), in units; its half-width swells and narrows
//  along it, about 2 m across, so it reads as a brook rather than a channel; narrower where it goes under the bridge)
const STREAM = (() => { const m = WORLD.metersPerUnit, P = WORLD.streamPts.map(([x, z]) => [x / m, z / m]), out = [];
  for (let n = 0; n < P.length - 1; n++) { const p0 = P[Math.max(0, n - 1)], p1 = P[n], p2 = P[n + 1], p3 = P[Math.min(P.length - 1, n + 2)];
    for (let s = 0; s < 8; s++) { const t = s / 8, t2 = t * t, t3 = t2 * t;
      out.push([0, 1].map(c => 0.5 * (2 * p1[c] + (-p0[c] + p2[c]) * t + (2 * p0[c] - 5 * p1[c] + 4 * p2[c] - p3[c]) * t2 + (-p0[c] + 3 * p1[c] - 3 * p2[c] + p3[c]) * t3))); } }
  out.push(P[P.length - 1]);
  let L = 0; const pts = out.map((p, n) => { if (n) L += Math.hypot(p[0] - out[n - 1][0], p[1] - out[n - 1][1]); return { x: p[0], z: p[1], s: L }; });
  const xs = pts.map(p => p.x), zs = pts.map(p => p.z), pad = 1.2 / m;
  return { pts, L, x0: Math.min(...xs) - pad, x1: Math.max(...xs) + pad, z0: Math.min(...zs) - pad, z1: Math.max(...zs) + pad }; })();
STREAM.sb = (() => { const B = WORLD.bridge, bx = (B.a[0] + B.b[0]) / 2, bz = (B.a[1] + B.b[1]) / 2; let best = Infinity, s = 0;
  for (const p of STREAM.pts) { const d = Math.hypot(p.x - bx, p.z - bz); if (d < best) { best = d; s = p.s; } } return s; })();
const streamHW = (s) => (0.97 + 0.08 * Math.sin(s / STREAM.L * 13 + 0.7) - 0.18 * Math.exp(-(((s - STREAM.sb) * WORLD.metersPerUnit / 0.9) ** 2))) / WORLD.metersPerUnit;
// (distance from the middle line, and how far along it, for a point)
function streamAt(x, z) { let best = Infinity, bs = 0; const P = STREAM.pts;
  for (let n = 1; n < P.length; n++) { const a = P[n - 1], b = P[n], dx = b.x - a.x, dz = b.z - a.z, l2 = dx * dx + dz * dz || 1;
    const t = Math.max(0, Math.min(1, ((x - a.x) * dx + (z - a.z) * dz) / l2)), d = Math.hypot(a.x + dx * t - x, a.z + dz * t - z);
    if (d < best) { best = d; bs = a.s + (b.s - a.s) * t; } }
  return { d: best, s: bs }; }
const inStream = (x, z) => { if (x < STREAM.x0 || x > STREAM.x1 || z < STREAM.z0 || z > STREAM.z1) return false; const q = streamAt(x, z); return q.d < streamHW(q.s); };
const inWater = (W, x, z) => { const F = W.fall, D = W.deck;
  return pondQ(W, x, z) < 1 || poolQ(W.basin, x, z) < 1 || inStream(x, z) ||
    (x > D.x0 && x < D.x1 && z > D.z0 && z < D.z1) ||   // (2026-11-07: the pond goes on under the deck to the bank, so all of it stands over water)
    (Math.abs(x - F.x) < F.w / 2 && z > F.z - 0.5 / W.metersPerUnit && z < W.basin.z); }; // (where the fall comes down into the pool)
// (the flush stepping stones' footprint, for keeping grass, tufts and flowers off them)
const onStones = (W, x, z, pad = 0) => { const T = W.stepping; return x > T.x0 - pad && x < T.x0 + T.count * T.depth + (T.count - 1) * T.gap + pad && z > T.z0 - pad && z < T.z1 + pad; };
// (the deck and its landing at the bridge's east end)
const onDeck = (W, x, z, pad = 0) => { const D = W.deck; return x < D.x1 + pad && ((x > D.x0 - pad && z > D.z0 - pad && z < D.z1 + pad) || (x > D.lx0 - pad && z > D.lz0 - pad && z < D.z0 + pad)); };
// (on it: 1 the planks, 2 by a rail (within e of it) -- rails on the deck's west, south and east sides and its north side
//  west of the landing; the landing has none: off the bridge on the west, out to the east path on the east)
const deckAt = (W, x, z, e = 1.2) => { const D = W.deck; if (!onDeck(W, x, z)) return 0;
  if (z < D.z0) return 1;
  return x < D.x0 + e || z > D.z1 - e || (x > D.x1 - e && z > D.z0 + e) || (z < D.z0 + e && x < D.in0) ? 2 : 1; };
// (the paved way from the bridge to the deck: near its line)
const onLink = (W, x, z, pad = 0) => { const m = W.metersPerUnit;
  for (const P of [W.deckPath, ...W.paths]) for (let n = 1; n < P.length; n++) { const ax = P[n - 1][0] / m, az = P[n - 1][1] / m, dx = P[n][0] / m - ax, dz = P[n][1] / m - az, l2 = dx * dx + dz * dz || 1;
    const t = Math.max(0, Math.min(1, ((x - ax) * dx + (z - az) * dz) / l2)); if (Math.hypot(ax + dx * t - x, az + dz * t - z) < 0.4 / m + pad) return true; }
  return false; };
const onBridge = (W, x, z, pad = 0) => { const B = W.bridge; return x > Math.min(B.a[0], B.b[0]) - pad && x < Math.max(B.a[0], B.b[0]) + pad && z > Math.min(B.a[1], B.b[1]) - B.w / 2 - pad && z < Math.max(B.a[1], B.b[1]) + B.w / 2 + pad; };
// (the house's floor -- the rooms, both galleries, the pergola, the living room and its porch -- and the steps off it)
const inRect = (r, x, z, pad = 0) => x > r[0] - pad && x < r[2] + pad && z > r[1] - pad && z < r[3] + pad;
const onFloor = (W, x, z, pad = 0) => W.house.floors.some(r => inRect(r, x, z, pad));
const stepAt = (W, x, z, pad = 0) => W.house.steps.find(s => x > s.x0 - pad && x < s.x1 + pad && z > s.z0 - pad && z < s.z1 + pad);
const inHouse = (W, x, z, pad = 0) => onFloor(W, x, z, pad) || !!stepAt(W, x, z, pad);
// (a step's top: the terrace and the treads are one level, 0.15 m, between the floor and the grass)
const stepY = (W, s) => s.y;
const inRockWall = (W, x, z, pad = 0) => { const R = W.rockWall; return x > R.x0 - pad && x < R.x1 + pad && z > R.z0 - pad && z < R.z1 + pad; };
// (behind the house, where the hill's edge is the back wall: no ground)
const offHill = (W, x, z) => x < W.ground.notch.x1 && z < W.ground.notch.z0;
const onHill = (W, x, z) => { const g = W.ground; return x > g.x0 && x < g.x1 && z > g.z0 && z < g.z1 && !offHill(W, x, z); };
// (the balcony out from a room's back wall: the room's clear span less the inset, from its outer edge to the back wall's
//  inner face -- the doorway through the wall is on it too. Hands back the room's span, or null)
const balconyAt = (W, x, z) => { const H = W.house, B = H.balcony;
  if (z < H.z0 - B.depth || z > H.z0 + H.wall) return null;
  return H.rooms.find(r => x > r[0] + B.inset && x < r[1] - B.inset) || null; };
// (the bridge's own frame: u along it from a, v across it; and the planks' top at u)
function bridgeUV(W, x, z) { const B = W.bridge, dx = B.b[0] - B.a[0], dz = B.b[1] - B.a[1], L = Math.hypot(dx, dz), ux = dx / L, uz = dz / L;
  return { u: (x - B.a[0]) * ux + (z - B.a[1]) * uz, v: -(x - B.a[0]) * uz + (z - B.a[1]) * ux, L, hw: B.w / 2 }; }
const bridgeY = (B, u, L) => 0.4 + B.arch * Math.sin(Math.PI * Math.max(0, Math.min(1, u / L)));

// ---- where one can stand (for the first-person walk, or anything else that needs it). standAt(x, z, r) ->
//  { ok: true, y, on }: y the top of what is underfoot, in units; on: 'grass', 'house', 'stones', 'bridge', 'deck'.
//  { ok: false, why }: 'outside' (past the fence), 'water', 'rail' (the bridge's, the deck's or a balcony's), 'blocked' (something
//  stands there: a wall, the rock wall, a heap of stones, a tree, the bench...), 'furniture' (a movable piece; y and on
//  are still given), 'edge' (the house's floor edge, 0.32 m up,
//  where no tread runs). On the steps on is 'house' and y the tread's top. r: the body's radius, in units -- the
//  whole circle has to be clear. Only what this file builds: the furniture the page places (FURN) is the page's to check.
//  The water is tested point by point, not with the way-finding's boxes round it, so the bank, the stones and the
//  bridge's ends can be walked right up to. Filled in by makeWorld; before that only the ground and the water count.
const STAND = { blocks: [], props: null };
function floorAt(W, x, z) {
  const F = W.fence, H = W.house, D = W.deck, q = bridgeUV(W, x, z);
  if (q.u >= 0 && q.u <= q.L && Math.abs(q.v) < q.hw + 0.6) return Math.abs(q.v) < q.hw - 1.6 ? { y: bridgeY(W.bridge, q.u, q.L), on: 'bridge' } : { why: 'rail' };
  // (2026-11-08: the balconies, past the fence line: the floor's height; their rails on the outer side and both ends)
  const bal = balconyAt(W, x, z);
  if (bal) { const B = H.balcony, e = 1.5;
    return z < H.z0 && (z < H.z0 - B.depth + e || x < bal[0] + B.inset + e || x > bal[1] - B.inset - e) ? { why: 'rail' } : { y: H.floor, on: 'house' }; }
  if (x < F.x0 + 1 || x > F.right - 1 || z < F.back + 1 || z > F.front - 1) return { why: 'outside' };
  const dk = deckAt(W, x, z); if (dk) return dk === 1 ? { y: 0, on: 'deck' } : { why: 'rail' };
  if (onStones(W, x, z)) return { y: 0, on: 'stones' };
  if (inWater(W, x, z)) return { why: 'water' };
  // (a hair of overlap: a point right on the line between two floor pieces, or between the floor and a step, is on one)
  if (onFloor(W, x, z, 0.05)) return { y: H.floor, on: 'house' };
  const s = stepAt(W, x, z, 0.05); if (s) return { y: stepY(W, s), on: 'house' };
  // (2026-11-07: the floor stands up off the grass; one goes up and down by the steps -- any of its edge without one is
  //  a plinth, 0.15 m wide here, more than the first-person walk's one sweep, so it cannot be stepped over. Round 2: every
  //  edge facing out has its tread now; this is left for safety)
  if (onFloor(W, x, z, 0.15 / W.metersPerUnit)) return { why: 'edge' };
  return { y: 0, on: 'grass' };
}
export function standAt(x, z, r = 0) {
  const W = WORLD, c = floorAt(W, x, z);
  if (!c.on) return { ok: false, why: c.why };
  for (let n = 0; r > 0 && n < 16; n++) { const a = n * Math.PI / 8, p = floorAt(W, x + Math.cos(a) * r, z + Math.sin(a) * r); if (!p.on) return { ok: false, why: p.why }; }
  for (const b of STAND.blocks) { const nx = Math.max(b[0], Math.min(x, b[2])), nz = Math.max(b[1], Math.min(z, b[3]));
    if ((nx - x) ** 2 + (nz - z) ** 2 < r * r || (x > b[0] && x < b[2] && z > b[1] && z < b[3])) return { ok: false, why: 'blocked' }; }
  // Movable furniture says so, with the floor height: sitting at a table puts the feet under it.
  if (STAND.props?.blocked(x, z, r)) return { ok: false, why: 'furniture', y: c.y, on: c.on };
  return { ok: true, y: c.y, on: c.on };
}
function* makeGround(G2, G1, G05, W) {
  const g = W.ground, H = W.house;
  // (the lawn: two blocks of earth under a top of grass in patches of three greens; the edges of the hill are stone)
  const N = g.notch;
  yield* G2.boxSteps(g.x0, -8, g.z0, g.x1, 0, g.z1, (x, y, z, i, j, k) => {
    if (inWater(W, x, z) || offHill(W, x, z)) return 0;   // (cut the whole water route below the -0.15 m surface)
    // (flush surfaces replace the grass layer; two coplanar tops otherwise flicker through each other)
    if (y > -2 && (onDeck(W, x, z, 1) || onStones(W, x, z, 1))) return 0;
    const edge = Math.min(x - g.x0, g.x1 - x, z - (x < N.x1 ? N.z0 : g.z0), g.z1 - z, z < N.z0 ? x - N.x1 : Infinity);
    if (y < -2) return edge < 6 + 4 * hash(i, 0, k, 3) ? pick(hash(i, j, k), C.stone, C.stone2, C.stoneD) : C.dirt;
    const n = fbm(x / 34, z / 34, 1), h = hash(i, j, k, 2);
    return n > 0.62 ? C.grass2 : n < 0.36 ? C.grass3 : (h < 0.12 ? C.grass2 : C.grass);
  });
  // (the hill's sides: stone falling away under the lawn, stepped and uneven -- seen below the fence in front. Each: its
  //  name (the noise's seed), where it starts, along x or z, from u0 to u1 of it, and which way is out. The back in two:
  //  behind the house on the back wall's line, east of it on the ground's edge, joined by a short side facing west)
  for (const [side, ox, oz, alongX, u0, u1, out] of [['front', g.x0, g.z1, true, 0, g.x1 - g.x0, 'z+'], ['right', g.x1, g.z0, false, 0, g.z1 - g.z0, 'x+'],
    ['left', g.x0, g.z0, false, N.z0 - g.z0, g.z1 - g.z0, 'x-'], ['back', g.x0, N.z0, true, 0, N.x1 - g.x0, 'z-'], ['back', g.x0, g.z0, true, N.x1 - g.x0, g.x1 - g.x0, 'z-'],
    ['jog', N.x1, g.z0, false, 0, N.z0 - g.z0, 'x-']]) {
    for (let u = u0; u < u1; u += 2) {
      const dep = 46 + 30 * noise2(u / 23, 0, side.length), out4 = 4 * noise2(u / 9, 3, side.length);
      for (let y = -8; y > -dep; y -= 2) { const step = Math.floor((-8 - y) / 14) * 3 + out4;
        const [x, z] = out === 'z+' ? [ox + u, oz + step] : out === 'z-' ? [ox + u, oz - step] : out === 'x+' ? [ox + step, oz + u] : [ox - step, oz + u];
        G2.box(x, y - 2, z, x + 2, y, z + 2, (xx, yy, zz, i, j, k) => (hash(i >> 1, j >> 1, k >> 1, 9) < 0.15 && y > -16) ? C.moss : pick(hash(i >> 1, j >> 1, k >> 1, 4), C.stone, C.stone2, C.stone, C.stoneD)); } }
  }
  // (the house's floors: in makeHouse. The walks round it -- the front gate to the west gallery, the house's east side to
  //  the back gate -- are pavers like those by the water: WORLD.paths, laid in makePond)
  // (grass tufts and a few small flowers, thicker toward the edges and the fence, never on the path or the floor)
  const onPath = (x, z) => inHouse(W, x, z, 4) || offHill(W, x - 3, z - 3) || inWater(W, x, z) || pondQ(W, x, z) < 1.25 ||
    onDeck(W, x, z, 2) || onStones(W, x, z, 2) || onBridge(W, x, z, 2) || onLink(W, x, z, 2) || inRockWall(W, x, z, 2) || inStream(x, z + 4) || inStream(x + 4, z) || inStream(x - 4, z);
  // (round 2: tufts of half-unit blocks cost the most of all -- a pixel or two each; now whole blocks, fewer, as in the picture's lawn)
  for (let x = g.x0 + 3; x < g.x1 - 3; x += 2) { yield; for (let z = g.z0 + 3; z < g.z1 - 3; z += 2) {
    const h = hash(Math.round(x * 2), 7, Math.round(z * 2), 11), r = Math.hypot(x, z), edgeD = Math.min(z - g.z0, g.z1 - z, g.x1 - x, x - g.x0);
    const dens = 0.012 + (edgeD < 30 ? 0.035 : 0) + (r > 70 ? 0.01 : 0) + 0.02 * fbm(x / 20, z / 20, 4);
    if (h > dens || onPath(x, z)) continue;
    const tall = 1 + Math.floor(hash(Math.round(x * 2), 8, Math.round(z * 2), 11) * (edgeD < 30 ? 3 : 2)), col = pick(hash(Math.round(x), 9, Math.round(z)), C.tuft, C.tuft2, C.tuftY, C.tuft);
    for (let t = 1; t <= tall; t++) G1.set(Math.floor(x), t, Math.floor(z), col);
  }
  }
}

// (2026-11-08, G2F: 2-unit blocks whose tops fall on the floor's height. The big flat things -- the floors, the two
//  ceilings, the balconies' decks -- in it: 1-unit blocks there were a quarter of the yard's triangles, each top its own
//  face, and the new house with them was slower to open and to draw than the old)
function makeHouse(G1, G2, G05, W, lights, G2F) {
  // (2026-11-07, round 2, Claude's own design -- see WORLD.house. Hands back what is walked round)
  const H = W.house, m = W.metersPerUnit, u = (v) => v / m, T = H.wall, F0 = H.floor, F1 = H.low, WG = H.west, Gy = H.gallery, PG = H.pergola, Lv = H.living, blocks = [];
  // (panes of clear glass, drawn apart as see-through quads: { alongX, a0, a1, y0, y1, c } -- c the wall's middle line)
  const panes = [];
  const pl = () => C.plasterW;
  // ---- the roofs: one pitch for both wings, so they meet in a valley and read as one house. The west wing's ridge runs
  //  north-south over the gallery and the living room, from the back fence to its gable over the front walk; the north
  //  wing's runs east-west over the rooms and their gallery and into the west wing's slope
  // (2026-11-08: both 0.2 m past the new back wall; the north wing's to 0.25 m past the east wall, as before. The same
  //  pitch, so the deeper north wing's ridge stands 5 cm over the west wing's where they meet)
  const pitch = (u(4.3) - H.eave) / u(2.875);
  const RW = { x0: u(-15.2), x1: u(-8.15), z0: H.z0 - u(0.2), z1: u(5.15), along: 'z' };
  const RN = { x0: (RW.x0 + RW.x1) / 2, x1: H.x1 + u(0.25), z0: H.z0 - u(0.2), z1: u(-1.95), along: 'x' };
  const roofs = [RN, RW];
  for (const r of roofs) { r.c = r.along === 'x' ? (r.z0 + r.z1) / 2 : (r.x0 + r.x1) / 2; r.half = (r.along === 'x' ? r.z1 - r.z0 : r.x1 - r.x0) / 2; r.k = pitch; r.ridge = H.eave + pitch * r.half; }
  const roofY = (r, x, z) => r.ridge - Math.abs((r.along === 'x' ? z : x) - r.c) * r.k;
  const inR = (r, x, z) => x > r.x0 && x < r.x1 && z > r.z0 && z < r.z1;
  const under = (x, z) => { let h = -1; for (const r of roofs) if (inR(r, x, z)) h = Math.max(h, roofY(r, x, z)); return h; };

  // ---- the floor, 0.32 m up: boards in the rooms, long boards down both galleries and across the living room; its
  //  edge, where it shows above a tread, dark boards -- no stone
  // (in G2F: i, k count 2-unit blocks; the dark joints as far apart as before. The front doors' sills, at the back of
  //  their recesses, are a dark row of the floor itself)
  const sillZ = Math.floor(H.z1 - 0.5) + 1 - T - H.doorIn;
  const floorC = (x, y, z, i, j, k) => {
    if (y < F0 - 1.2) return j % 3 === 0 ? C.timberD : C.plankD;
    if (Math.abs(z - sillZ - 1) < 1.01 && H.doors.some(c => Math.abs(x - c) < H.doorW / 2)) return C.plankD;
    if (z < Gy.z0 && x > WG.x1) return (k & 3) === 0 && hash(i >> 2, 0, k, 5) < 0.9 ? C.plankD : (hash(i >> 3, 0, k >> 2, 6) < 0.5 ? C.plank : C.plank2);   // (the rooms)
    if (x < WG.x1 - 3) return (i % 4 === 0) ? C.plankD : ((k + (i >> 2) * 11) % 16 === 0 ? C.plankD : (hash(i >> 2, 0, k >> 3, 12) < 0.5 ? C.plank : C.plank2));   // (the picture gallery)
    if (z < Gy.z1) return (k % 4 === 0) ? C.plankD : ((i + (k >> 2) * 11) % 16 === 0 ? C.plankD : (hash(i >> 3, 0, k >> 2, 12) < 0.5 ? C.plank : C.plank2));   // (the covered gallery)
    return (k % 3 === 0) ? C.plankD : ((i + Math.floor(k / 3) * 13) % 19 === 0 ? C.plankD : (hash(i >> 3, 0, Math.floor(k / 3), 16) < 0.5 ? C.plank : C.plank2)); };   // (the living room)
  for (const [x0, z0, x1, z1] of H.floors) G2F.box(x0, -0.6, z0, x1, F0, z1, floorC);
  // ---- the terrace and the treads, 0.15 m: the terrace's planks running out toward the lawn, the treads' along them
  for (const s of H.steps) { const alongX = s.x1 - s.x0 > s.z1 - s.z0, terrace = s === H.steps[0];
    G1.box(s.x0, -0.6, s.z0, s.x1, s.y, s.z1, (x, y, z, i, j, k) => {
      if (y < s.y - 1.2) return C.plankD;
      if (terrace) return (k % 6 === 0) ? C.plankD : (hash(i >> 4, 0, Math.floor(k / 6), 9) < 0.5 ? C.plank2 : C.plank);
      return ((alongX ? k : i) % 4 === 0) ? C.plankD : (hash(alongX ? i >> 4 : i, 0, alongX ? k : k >> 4, 17) < 0.5 ? C.plank : C.plank2); }); }

  // ---- a wall from (x0, z0) to (x1, z1), up to the roof over it; holes [a0, a1, y0, y1] along it (doors from the floor,
  //  windows -- glazed, lit warm -- with a sill); plaster in a timber frame: posts about every metre and round the holes,
  //  a rail at the foot and under the eaves. What is walked round: the wall but its doorways.
  //  (2026-11-08: a fifth entry 'clear' -- clear glass: framed and silled, but no glass blocks and no warm light; the
  //  pane goes to panes, so the light and the eye go through it. Still walked round, like the rest of the wall)
  //  (2026-11-09: a sixth entry 'lit' -- clear glass that keeps the warm light of a lit window: rooms 1 and 3's windows
  //  to the covered gallery, chosen clear by their owners, the curtain inside as before)
  const wall = (x0, z0, x1, z1, holes = []) => {
    const alongX = x1 - x0 > z1 - z0, a0 = alongX ? x0 : z0, a1 = alongX ? x1 : z1, zc = (z0 + z1) / 2, xc = (x0 + x1) / 2, t = (alongX ? z1 - z0 : x1 - x0) / 2 + 0.6;
    G1.fill(x0, F0, z0, x1, u(5) + 1, z1, (x, y, z) => { const a = alongX ? x : z; if (y > under(x, z)) return false;
      return !holes.some(h => a > h[0] && a < h[1] && y > h[2] && y < h[3]); }, pl);
    const B = (b0, y0, b1, y1, c) => alongX ? G1.box(b0, y0, zc - t, b1, y1, zc + t, c) : G1.box(xc - t, y0, b0, xc + t, y1, b1, c);
    const n = Math.max(1, Math.round((a1 - a0) / (1.1 / m)));
    for (let q = 0; q <= n; q++) { const a = Math.min(a1 - 1.5, Math.max(a0 + 1.5, a0 + (a1 - a0) * q / n)); if (holes.some(h => a > h[0] - 3 && a < h[1] + 3)) continue; B(a - 1.5, F0, a + 1.5, Math.min(H.eave, under(alongX ? a : xc, alongX ? zc : a)), C.timber); }
    for (const h of holes) { B(h[0] - 1.5, F0, h[0], h[3] + 1.5, C.timberD); B(h[1], F0, h[1] + 1.5, h[3] + 1.5, C.timberD); B(h[0] - 1.5, h[3], h[1] + 1.5, h[3] + 1.5, C.timberD);
      if (h[2] > F0 + 1) { B(h[0] - 1.5, h[2] - 1.5, h[1] + 1.5, h[2], C.timberD);
        const mid = (h[0] + h[1]) / 2, warm = () => lights.push({ p: alongX ? [mid, (h[2] + h[3]) / 2, zc] : [xc, (h[2] + h[3]) / 2, mid], c: [1, 0.72, 0.4], r: 30, k: 0.6, g: 26, ga: 0.38 });
        if (h[4] === 'clear') { panes.push({ alongX, a0: h[0], a1: h[1], y0: h[2], y1: h[3], c: alongX ? zc : xc }); if (h[5] === 'lit') warm(); continue; }
        const glass = (x, y, z) => { const a = alongX ? x : z; return Math.abs(a - mid) < 0.6 || Math.abs(y - (h[2] + h[3]) / 2) < 0.6 ? C.timberD : C.window; };
        alongX ? G1.box(h[0], h[2], zc - 0.5, h[1], h[3], zc + 0.5, glass) : G1.box(xc - 0.5, h[2], h[0], xc + 0.5, h[3], h[1], glass);
        warm(); } }
    for (const y of [F0, H.eave - 4]) for (let a = a0; a < a1; a += 1) if (!holes.some(h => a + 0.5 > h[0] - 1.5 && a + 0.5 < h[1] + 1.5 && y + 1 > h[2] - 1.5 && y + 1 < h[3] + 1.5)) B(a, y, a + 1, y + (y === F0 ? 3 : 2.5), C.timberD);
    // (walked round: the wall and its frame, split at the doorways. 2026-11-08: the frame counts as wall, so a doorway's
    //  hole is its clear width -- 1.4 m, as agreed with Codex for two side by side or one carried)
    const doors = holes.filter(h => h[2] <= F0 + 1).sort((p, q) => p[0] - q[0]); let s = a0;
    for (const h of [...doors, [a1, a1]]) { if (h[0] > s) blocks.push(alongX ? [s, zc - t, h[0], zc + t] : [xc - t, s, xc + t, h[0]]); s = h[1]; }
  };
  const win = (c, w = 1.2) => [c - w / 2 / m, c + w / 2 / m, F0 + 1.0 / m, F0 + 2.0 / m], door = (c, w = H.doorW) => [c - w / 2, c + w / 2, F0 - 1, F0 + H.doorH];
  const rooms = H.rooms, mid = ([a, b]) => (a + b) / 2;
  // (back, on the north fence line: in each room clear glass floor to door-head either side of the balcony door; in the
  //  common corner a high window over the photo)
  const clear = ([a, b], y0, y1) => [a, b, y0, y1, 'clear'];
  wall(H.x0, H.z0, H.x1, H.z0 + T, [clear([u(-14.4), u(-13.2)], F0 + u(1.95), F0 + u(2.25)), ...H.backDoors.map(c => door(c)), ...H.backGlass.map(s => clear(s, F0 + 2, F0 + H.doorH))]);
  wall(H.x0, H.z0 + T, H.x0 + T, WG.z1);                                                      // (the west wall, on the west fence line: the pictures' wall; the gallery open at its south end)
  const frontWins = H.frontWins.map(c => [...win(u(c), 1.0), 'clear', 'lit']);
  wall(rooms[0][0] - T, H.z1 - T, H.x1, H.z1, [...H.doors.map(c => door(c)), ...frontWins]);   // (the rooms' fronts, on the covered gallery)
  for (const r of rooms) wall(r[0] - T, H.z0 + T, r[0], H.z1 - T);                            // (west of each room: the common corner's wall, then the partitions)
  wall(H.x1 - T, H.z0 + T, H.x1, H.z1 - T, H.eastGlass.map(s => clear(s, F0 + u(0.6), F0 + u(2.25))));   // (east: the fourth room's clear window, to the morning)

  // ---- each room's own inner face (2026-11-08, DeepSeek: "each room's inside wall one thin layer, its own material,
  //  so a room's colour is its own"). The last course of white plaster on all four inner walls becomes that room's
  //  white (LINEN); a block carries its room number, so the wall, the doorways, the timber and the walking blocks are
  //  never touched -- only the face a room sees. The dado (0.9 m) takes the accent colour. The colours themselves are
  //  multiplied into the baked light at run time (paintLinens in buildWorld), applied by props.bindRoom.
  const linerZ = [H.z0 + T, H.z1 - T], liners = [], dadoY = F0 + u(0.9);
  const liner = (i, k, wall, dado) => { const [j0, j1] = G1.r(F0, u(5));
    for (let j = j0; j <= j1; j++) if (G1.get(i, j, k) === C.plasterW) G1.set(i, j, k, G1.oy + (j + 0.5) * G1.s < dadoY ? dado : wall); };
  for (const [n, [a, b]] of rooms.entries()) {
    const wall = LINEN[n + 1], dado = LINEN_DADO[n + 1];
    liners.push({ room: n + 1, box: [a - T, H.z0, b + T, H.z1] });
    const wi = G1.r(a - T, a)[1], ei = G1.r(b, b + T)[0], nk = G1.r(H.z0, H.z0 + T)[1], sk = G1.r(H.z1 - T, H.z1)[0];
    const [ka, kb] = G1.r(linerZ[0], linerZ[1]), [ia, ib] = G1.r(a, b);
    for (let k = ka; k <= kb; k++) { liner(wi, k, wall, dado); liner(ei, k, wall, dado); }
    for (let i = ia; i <= ib; i++) { liner(i, nk, wall, dado); liner(i, sk, wall, dado); }
  }

  drawRoomSurfaces({ G1, G2F }, C, W, ROOMS, LINEN, LINEN_DADO);

  // (2026-11-07, user: "doors set back; timber frame and white wall in layers, windows, wisteria, lamps -- not a row of
  //  the same box". On the gallery side of the rooms' front wall: dark boards to 0.9 m with a rail on them, a box of
  //  flowers under each window, a lamp on the wall between each window and its door and on the partitions. Each room's
  //  doorway goes 0.45 m into the room, cased in dark wood)
  // (wz: the wall's face as its blocks fall)
  const wz = Math.floor(H.z1 - 0.5) + 1, wy = F0 + 0.9 / m, byDoor = (x) => H.doors.some(c => Math.abs(x - c) < H.doorW / 2 + 1.5);
  G05.fill(Gy.x0, F0, wz, H.x1, wy + 1.5, wz + 0.5, (x) => !byDoor(x), (x, y, z, i) => y > wy ? C.timberD : (i % 7 === 0 ? C.timberD : C.timber));
  for (const [a0, a1] of frontWins) { const sy = F0 + 1.0 / m - 2;
    G05.box(a0 - 1, sy - 4, wz, a1 + 1, sy, wz + 5, (x, y, z) => (y > sy - 1 || z > wz + 4) ? C.timberD : C.plank2);
    G05.fill(a0, sy, wz + 0.5, a1, sy + 4, wz + 4.5, (x, y, z) => hash(Math.floor(x), Math.floor(y * 2), Math.floor(z), 28) < 0.75, (x, y, z, i, j, k2) => hash(i, j, k2, 29) < 0.35 ? pick(hash(i, j, k2, 30), C.flR, C.flW, C.hyd3, C.flY) : C.bush2);
    blocks.push([a0 - 1, wz, a1 + 1, wz + 5]); }
  for (const xm of [-10.5, -8.5, -4.3, -0.1]) { const x = xm / m, y = F0 + 1.95 / m;   // (2026-11-08: between the first door and its window, and on the partitions)
    G05.box(x - 0.5, y - 1, wz, x + 0.5, y, wz + 3, C.iron); lanternAt(G05, x, y + 1, wz + 3, lights, 0.42, 0.45); }
  for (const c of H.doors) { const d0 = wz - T - H.doorIn, d1 = wz - T, e0 = c - H.doorW / 2, e1 = c + H.doorW / 2, top = F0 + H.doorH;
    G1.box(e0 - 3, F0, d0, e0, top + 3, d1, C.timberD); G1.box(e1, F0, d0, e1 + 3, top + 3, d1, C.timberD); G1.box(e0, top, d0, e1, top + 3, d1, C.timberD);
    // (the sill at the back of the recess, flush with the floor: coloured in floorC)
    blocks.push([e0 - 3, d0, e0, d1], [e1, d0, e1 + 3, d1]); }
  // (the west wall, inside: the same dark boards to 0.9 m, from the reading corner to the gallery's open end)
  const wx = Math.floor(H.x0 + T - 0.5) + 1;
  G05.box(wx, F0, Gy.z0, wx + 0.5, wy + 1.5, WG.z1, (x, y, z, i, j, k2) => y > wy ? C.timberD : (k2 % 7 === 0 ? C.timberD : C.timber));

  // ---- posts and beams, one height all round (2.3 m over the floor) so the eaves run level: the covered gallery's open
  //  side, between the picture gallery and the living room, the living room's open east side, the west wing's south end,
  //  and the terrace's outer side (its posts standing on the terrace). Brackets under the beams
  const post = (x, z, top, y0 = F0) => { G1.box(x - 3, y0, z - 3, x + 3, top, z + 3, C.timber); blocks.push([x - 3.6, z - 3.6, x + 3.6, z + 3.6]); };
  const beamY = F0 + 2.3 / m, rT = beamY + 7, pz = Gy.z1 - 3, px = WG.x1 - 3, lE = Lv.x1 - 3, lS = WG.z1 - 3, pE = PG.x1 - 3;
  const bx = (x0, x1, z) => G1.box(x0, beamY, z - 2.5, x1, rT, z + 2.5, C.timberD), bz = (z0, z1, x) => G1.box(x - 2.5, beamY, z0, x + 2.5, rT, z1, C.timberD);
  const brace = (x, z, dx, dz) => G1.line([x, beamY - 9, z], [x + dx * 10, beamY + 1, z + dz * 10], 1.2, 1.2, C.timber);
  const gPosts = [px, lE, pE, u(-2.5), u(0.8), H.x1 - u(0.1)], wPosts = [pz, u(-0.15), u(1.75), u(3.2), lS], lPosts = [pz, u(0.05), u(2.3), lS], tPosts = [pz, u(1.15), lS];
  for (const x of gPosts) post(x, pz, rT);
  for (const z of wPosts.slice(1)) post(px, z, rT);
  for (const z of lPosts.slice(1)) post(lE, z, rT);
  for (const z of tPosts.slice(1)) post(pE, z, rT, F1);
  bx(px - 2.5, H.x1, pz); bz(pz, lS + 2.5, px); bz(pz, lS + 2.5, lE); bx(H.x0 + T, lE + 2.5, lS); bz(pz, lS + 2.5, pE);
  for (const x of gPosts) for (const s of [-1, 1]) if (!(s < 0 && x <= px) && !(s > 0 && x > Gy.x1 - 10)) brace(x, pz, s, 0);
  for (const [x, zs] of [[px, wPosts], [lE, lPosts], [pE, tPosts]]) for (const z of zs) for (const s of [-1, 1]) if (!(s < 0 && z <= pz) && !(s > 0 && z >= lS)) brace(x, z, 0, s);
  // (the ceilings, warm boards on the beams: over the covered gallery, and one over the whole west wing -- reading corner,
  //  picture gallery and living room)
  // (2026-11-08: in G2F, its underside 0.5 below rT, over the beams' tops; kept 1.2 inside the east gable)
  // (2026-11-09: the covered gallery's stops at the beam's middle line, pz, not its outer face: ending at pz + 2.5 its
  //  edge and the beam's face were the same plane, a strip that flickered seen from the lawn. From outside it is the
  //  same beam with the boards behind it)
  // (2026-11-09: and one over rooms 2-4, the boards and height room 1 has had under the west wing's. It starts where
  //  that one ends, inside the partition, and stops inside the back, front and east walls, so no edge of it shows.
  //  Before it those rooms looked up into the roof's stepped underside: flicker, and dark teeth where it met the walls)
  const boards = (alongZ, s) => (x, y, z, i, j, k2) => ((alongZ ? i : k2) % 3 === 0) ? C.timberD : (hash(alongZ ? i : i >> 2, 0, alongZ ? k2 >> 2 : k2, s) < 0.5 ? C.plank2 : C.plank);
  const ceilRects = [[px - 2.5, H.z1, H.x1 - 1.2, pz], [H.x0 + T, H.z0 + T, lE + 2.5, lS + 2.5], [lE + 2.5, H.z0 + T / 2, H.x1 - 1.2, H.z1 - T / 2]];
  for (const [n, [x0, z0, x1, z1]] of ceilRects.entries()) G2F.box(x0, rT - 0.6, z0, x1, rT + 1.1, z1, n === 0 ? boards(false, 13) : boards(true, 19));
  // (their tops, between them and the roof, are never seen: buildWorld's cull leaves them out)
  const ceilY = G2F.oy + (G2F.r(rT - 0.6, rT + 1.1, G2F.oy)[1] + 1) * G2F.s;
  const ceilings = ceilRects.map(r => ({ r, y: ceilY }));
  // (the gables: over the covered gallery's open east end, plaster in a frame; and the west wing's to the front walk, a
  //  round window of warm glass in it -- king post, collar, struts)
  G1.fill(H.x1 - T, rT, H.z1, H.x1, RN.ridge, Gy.z1 + 3, (x, y, z) => y < under(x, z), (x, y, z, i, j, k2) => j % 9 === 0 ? C.timber : pl());
  const gy = rT + 30;
  G1.fill(H.x0, rT, lS - 1.5, lE + 3, RW.ridge, lS + 1.5, (x, y, z) => y < roofY(RW, x, 0) - 1, (x, y, z, i, j, k2) => {
    const d = Math.abs(x - RW.c), yy = y - rT, rr = Math.hypot(x - RW.c, y - gy);
    if (rr < 6.5) return rr > 5.4 || d < 0.6 || Math.abs(y - gy) < 0.6 ? C.timberD : C.window;
    if (d < 1.6 || Math.abs(yy - 14) < 1.2 || Math.abs(roofY(RW, x, 0) - y - 2) < 1.6) return C.timber;
    if (Math.abs(yy - (d - 8) * 0.5) < 1.3 && d > 8 && yy < 14) return C.timber;
    return pl(); });
  lights.push({ p: [RW.c, gy, lS + 2], c: [1, 0.72, 0.4], r: 26, k: 0.45, g: 14, ga: 0.4 });

  // ---- the wisteria terrace: rafters east-west from the living room's beam to the terrace's, battens over them, the
  //  vine thick on top and hanging all along, strings of small lights looping under it
  for (let z = PG.z0 + 4; z < PG.z1 - 1; z += 0.45 / m) G1.box(lE - 2.5, rT, z - 1, pE + 4, rT + 2.5, z + 1, C.timber);
  for (const xm of [-7.6, -6.5]) G1.box(u(xm) - 0.8, rT + 2.5, PG.z0 + 2, u(xm) + 0.8, rT + 3.5, PG.z1, C.timberD);

  // ---- the roofs: slate in courses, stepped as they fall, barge boards at the gable ends, ridge caps
  // (2026-11-07: in 2-unit blocks -- three roofs in 1-unit strips came to 0.8 million triangles, half the yard's)
  const slate = (d, half, i, j, k2) => { const course = Math.floor((half - d) / 4), lip = ((half - d) % 4) < 2; if (d < 2) return C.roofL; return lip ? C.roof2 : (hash(i, course, k2, 21) < 0.2 ? C.roofL : C.roof); };
  for (const r of roofs) { const hidden = (x, z) => under(x, z) > roofY(r, x, z) + 0.5;
    if (r.along === 'x') for (let z = Math.floor(r.z0 / 2) * 2; z < r.z1; z += 2) { const t = roofY(r, 0, z + 1) + 2.5, d = Math.abs(z + 1 - r.c);
      G2.box(r.x0, t - 4.5, z, r.x1, t, z + 2, (x, y, zz, i, j, k2) => hidden(x, zz) ? 0 : (x > r.x1 - 2) ? C.timberD : slate(d, r.half, i, j, k2)); }
    else for (let x = Math.floor(r.x0 / 2) * 2; x < r.x1; x += 2) { const t = roofY(r, x + 1, 0) + 2.5, d = Math.abs(x + 1 - r.c);
      G2.box(x, t - 4.5, r.z0, x + 2, t, r.z1, (xx, y, z, i, j, k2) => hidden(xx, z) ? 0 : (z < r.z0 + 2 || z > r.z1 - 2) ? C.timberD : slate(d, r.half, i, j, k2)); }
    if (r.along === 'x') G2.fill(r.x0, r.ridge + 1.5, r.c - 2, r.x1, r.ridge + 5, r.c + 2, (x, y, z) => !hidden(x, z), C.roof2);
    else G2.fill(r.c - 2, r.ridge + 1.5, r.z0, r.c + 2, r.ridge + 5, r.z1, (x, y, z) => !hidden(x, z), C.roof2); }

  // ---- pictures: on the rooms' front wall in the covered gallery, and down the west gallery's west wall
  const art = [C.waterL, C.leaf2, C.blos, C.flY, C.hyd1, C.umbB, C.leaf3, C.tea, C.cloud2];
  // (a, along the wall; f, the wall's face; onX: the wall runs along x and faces +z, else along z facing +x)
  const picture = (a, f, w, h, seed, onX, y0 = F0 + 1.35 / m) => { const B = (a0, y0_, f0, a1, y1, f1, c) => onX ? G05.box(a0, y0_, f0, a1, y1, f1, c) : G05.box(f0, y0_, a0, f1, y1, a1, c);
    B(a - w / 2 - 1, y0 - 1, f, a + w / 2 + 1, y0 + h + 1, f + 1.2, C.timberD);
    B(a - w / 2, y0, f + 0.5, a + w / 2, y0 + h, f + 1.5, (xx, y, zz, i, j, k2) => { const aa = onX ? xx : zz, v = (y - y0) / h, hz = 0.4 + 0.25 * Math.sin((aa - a) / w * 6 + seed);
      // (a little landscape: sky, a band of hills or water, the ground with flowers in it)
      return v > hz + 0.25 ? (seed % 2 ? C.cloud2 : C.waterL) : v > hz ? art[(seed + 1) % 6] : (hash((i + k2) >> 1, j >> 1, 0, seed) < 0.3 ? art[(seed + 2) % 6] : art[(seed % 2) ? 6 : 1]); }); };
  let ps = 0;
  for (const xm of [-7.75, -5.05, 0.65, 3.35]) picture(u(xm), H.z1, 0.56 / m, 0.72 / m, ps++, true);   // (either side of the second and fourth doors)
  for (const xm of H.frontWins) { const x = xm / m, z = H.z1, y0 = F0 + 2.08 / m, w = 0.8 / m, h = 0.22 / m;   // (a long narrow one above each window)
    G05.box(x - w / 2 - 1, y0 - 1, z, x + w / 2 + 1, y0 + h + 1, z + 1.2, C.timberD);
    G05.box(x - w / 2, y0, z + 0.5, x + w / 2, y0 + h, z + 1.5, (xx, y, zz, i, j) => { const v = (y - y0) / h, hz = 0.45 + 0.3 * Math.sin((xx - x) / w * 9 + ps);
      return v > hz + 0.2 ? C.cloud2 : v > hz ? art[(ps + 3) % 6] : (hash(i >> 1, j, 0, ps) < 0.3 ? C.blos : C.leaf2); }); ps++; }
  // (2026-11-07, user: "a 2 m gallery on the west, the pictures on its west wall": five, big and small in turn, a lamp
  //  between each two)
  [[-3.2, 0.95, 0.68], [-1.45, 0.55, 0.78], [0.3, 1.1, 0.72], [2.05, 0.55, 0.78], [3.75, 0.95, 0.68]].forEach(([zm, w, h]) => picture(u(zm), wx, u(w), u(h), ps++, false, F0 + u(1.62 - h / 2)));
  for (const zm of [-2.32, -0.57, 1.18, 2.9]) { const z = u(zm), y = F0 + 1.95 / m;
    G05.box(wx, y - 1, z - 0.5, wx + 3, y, z + 0.5, C.iron); lanternAt(G05, wx + 3, y + 1, z, lights, 0.42, 0.45); }

  // (lanterns: hung from the beams between the posts, one in each room, one in the reading corner, two low over the
  //  living room's tables, two under the terrace's beam)
  const lantern = (x, y, z, hang) => {
    if (hang) G05.box(x - 0.25, y + 3.5, z - 0.25, x + 0.25, y + 3.5 + hang, z + 0.25, C.iron);
    G05.box(x - 2.6, y + 3, z - 2.6, x + 2.6, y + 3.8, z + 2.6, C.timberD); G05.box(x - 2.6, y - 3.8, z - 2.6, x + 2.6, y - 3, z + 2.6, C.timberD);
    G05.box(x - 2.2, y - 3, z - 2.2, x + 2.2, y + 3, z + 2.2, (xx, yy, zz) => (Math.abs(Math.abs(xx - x) - 2) < 0.3 && Math.abs(Math.abs(zz - z) - 2) < 0.3) ? C.timberD : C.lamp);
    lights.push({ p: [x, y, z], c: [1, 0.68, 0.32], r: 40, k: 1.15, g: 22 }); };
  for (let n = 1; n < gPosts.length; n++) lantern((gPosts[n - 1] + gPosts[n]) / 2, beamY - 6, pz, 2);
  for (let n = 1; n < wPosts.length; n++) lantern(px, beamY - 6, (wPosts[n - 1] + wPosts[n]) / 2, 2);
  for (let n = 1; n < tPosts.length; n++) lantern(pE, beamY - 6, (tPosts[n - 1] + tPosts[n]) / 2, 2);
  for (const [xm, zm] of [[-10.95, 0.6], [-10.2, 3.35]]) lantern(u(xm), beamY - 8, u(zm), rT - beamY + 8 - 3.5);
  // (2026-11-09, user: "the rods must reach the ceiling". They were 4 long, about 20 cm short of the boards: the rooms'
  //  and the common corner's lanterns hung in the air. Now each rod runs up into the ceiling, a small dark rose under it)
  const ceilLow = G2F.oy + G2F.r(rT - 0.6, rT + 1.1, G2F.oy)[0] * G2F.s, roomY = F0 + 2.05 / m;
  for (const x of [...rooms.map(mid), (H.x0 + rooms[0][0]) / 2]) { const z = (H.z0 + H.z1) / 2;
    lantern(x, roomY, z, ceilLow + 0.3 - roomY - 3.5); G05.box(x - 1.5, ceilLow - 1.1, z - 1.5, x + 1.5, ceilLow + 0.3, z + 1.5, C.timberD); }
  // (wisteria: hanging bunches along the covered gallery's beam where it looks out, and thick over the terrace)
  // (the bunches swing from where they hang -- the gallery's beam, the terrace's rafters; drop: the longest bunch there)
  const bunch = (x, y, z, len, drop) => { const HC = hangColors(y, drop, ['wist', 'wist2', 'wist3']);
    for (let t = 0; t < len; t += 0.5) { const w = (1 - t / len) * 1.8 + 0.4;
      G05.fill(x - w, y - t - 0.5, z - w, x + w, y - t, z + w, (xx, yy, zz) => Math.hypot(xx - x, zz - z) < w && hash(Math.floor(xx * 2), Math.floor(yy * 2), Math.floor(zz * 2), 23) < 0.8,
        (xx, yy, zz, i, j, k2) => pick(hash(i, j, k2, 24), HC.wist, HC.wist2, HC.wist3, HC.wist)); } };
  const leafy = (x0, y0, z0, x1, y1, z1, dens = 0.55) => G05.fill(x0, y0, z0, x1, y1, z1, (x, y, z) => hash(Math.floor(x * 2), Math.floor(y * 2), Math.floor(z * 2), 25) < dens, (x, y, z, i, j, k2) => hash(i, j, k2, 26) < 0.2 ? C.leaf2 : C.vine);
  let n = 0;
  for (let x = lE + 6; x < Gy.x1 - 4; x += 3.2 + hash(n, 0, 0, 27) * 2.5) { n++; if (hash(n, 6, 0, 27) < 0.45) continue;   // (in loose clusters, not a curtain)
    leafy(x - 2.5, beamY - 1, pz + 1, x + 2.5, beamY + 3, pz + 5); if (hash(n, 2, 0, 27) < 0.8) bunch(x, beamY, pz + 3, 4 + hash(n, 3, 0, 27) * 5, 9); }
  // (over the terrace: the vine in clumps on the battens, purple through it -- in whole blocks; in half ones, scattered,
  //  it was 1.3 million triangles. Kept clear of the eaves on its two inner sides)
  G1.fill(u(-8.1), rT + 2.4, u(-1.9), pE + 4, rT + 7, PG.z1 + 1, (x, y, z) => y - rT - 2.4 < 0.8 + 4 * fbm(x / 9, z / 9, 41),
    (x, y, z, i, j, k2) => { const h = hash(i, j, k2, 42); return h < 0.62 ? pick(hash(i, j, k2, 43), C.wist, C.wist2, C.wist3) : h < 0.72 ? C.leaf2 : C.vine; });
  for (let z = PG.z0 + 4; z < PG.z1 - 3; z += 4.5 + hash(n, 0, 1, 27) * 2.5) { n++;
    for (const xf of [0.15, 0.5, 0.85]) { if (hash(n, Math.round(xf * 10), 2, 27) < 0.2) continue;
      const x = lE + (pE - lE) * (xf + (hash(n, Math.round(xf * 10), 3, 27) - 0.5) * 0.18);
      bunch(x, rT, z + (hash(n, Math.round(xf * 10), 5, 27) - 0.5) * 2, 6 + hash(n, Math.round(xf * 10), 4, 27) * 9, 15); } }
  // (the strings of lights: looping across under the terrace's rafters, and from the covered gallery's open east end out to the tree)
  for (let z = PG.z0 + 6, q = 0; z < PG.z1 - 6; z += 1.2 / m, q++) for (let t = 0; t <= 1; t += 1 / 30) {
    const xx = lE + 2.5 + (pE - lE - 5) * t, zz = z + 0.4 / m * Math.sin(t * Math.PI), y = rT - 1 - 4 * 4 * t * (1 - t);
    G05.set(Math.floor(xx * 2), Math.floor(y * 2), Math.floor(zz * 2), C.iron);
    if (Math.round(t * 30) % 5 === 2) { G05.box(xx - 0.5, y - 1.5, zz - 0.5, xx + 0.5, y - 0.5, zz + 0.5, C.bulb); lights.push(Math.round(t * 30) === 12 && q % 2 === 0 ? { p: [xx, y - 1, zz], c: [1, 0.75, 0.4], r: 22, k: 0.4, g: 3.5 } : { p: [xx, y - 1, zz], r: 0, g: 3.5 }); } }
  const T0 = [Gy.x1 - 2, H.eave - 2, Gy.z1 - 2], T1 = [W.tree.x - 40, 84, W.tree.z + 30];
  for (let t = 0; t <= 1; t += 1 / 40) { const x = T0[0] + (T1[0] - T0[0]) * t, z = T0[2] + (T1[2] - T0[2]) * t, y = T0[1] + (T1[1] - T0[1]) * t - 8 * 4 * t * (1 - t);
    G05.set(Math.floor(x * 2), Math.floor(y * 2), Math.floor(z * 2), C.iron);
    if (Math.round(t * 40) % 3 === 0) { G05.box(x - 0.5, y - 1.5, z - 0.5, x + 0.5, y - 0.5, z + 0.5, C.bulb); lights.push(Math.round(t * 40) % 9 === 0 ? { p: [x, y - 1, z], c: [1, 0.75, 0.4], r: 16, k: 0.35, g: 3.5 } : { p: [x, y - 1, z], r: 0, g: 3.5 }); } }

  // ---- the balconies (2026-11-08, user: "out from the north wall, hanging over the slope; one can stand and walk on
  //  them, a rail on the outer side"): one per room, the floor's boards carried straight out through the balcony door,
  //  a dark edge beam, a 1.1 m rail -- posts, top and foot rails, slats -- on the outer side and both ends, and two
  //  struts under each down to the stone of the hill's side. Open to the sky but the 0.2 m of eave
  const Bc = H.balcony;
  for (const [r0, r1] of rooms) { const x0 = r0 + Bc.inset, x1 = r1 - Bc.inset, z0 = H.z0 - Bc.depth, z1 = H.z0, top = F0 + Bc.rail;
    G2F.box(x0, F0 - 4, z0, x1, F0, z1, (x, y, z, i, j, k) => y < F0 - 1.2 || z < z0 + 2 ? C.timberD : (i % 4 === 0 ? C.plankD : (hash(i >> 2, 0, k >> 2, 18) < 0.5 ? C.plank : C.plank2)));
    G1.box(x0, F0 - 8, z0, x1, F0 - 4, z0 + 3, C.timberD);
    // (the rail: outer side, then the two ends back to the wall)
    const runs = [[x0, z0, x1, z0 + 1.5], [x0, z0, x0 + 1.5, z1], [x1 - 1.5, z0, x1, z1]];
    for (const [a0, b0, a1, b1] of runs) { const alongX = a1 - a0 > b1 - b0, L = alongX ? a1 - a0 : b1 - b0;
      const R = (s0, y0, s1, y1, c) => alongX ? G1.box(a0 + s0, y0, b0, a0 + s1, y1, b1, c) : G1.box(a0, y0, b0 + s0, a1, y1, b0 + s1, c);
      R(0, top - 1.5, L, top, C.railD); R(0, F0 + 1, L, F0 + 2.5, C.railT);
      const n = Math.max(1, Math.round(L / (0.95 / m)));
      for (let q = 0; q <= n; q++) { const s = Math.min(L - 2, Math.max(0, L * q / n - 1)); R(s, F0, s + 2, top, C.railT); }
      for (let s = 3; s < L - 2; s += 4) R(s, F0 + 2.5, s + 1, top - 1.5, C.railT); }
    for (const x of [x0 + u(0.5), x1 - u(0.5)]) G1.line([x, F0 - 6, z0 + 3], [x, F0 - 40, z1 - 3], 1.3, 1.3, C.timber); }
  return { blocks, panes, ceilings, liners };
}

function* makeTree(G2, G4, G05, W, lights) {
  const C = SWAY_COLORS;
  const TR = W.tree, cx = TR.x, cz = TR.z, m = W.metersPerUnit;
  // (2026-11-08: moved beside the house, it is cut back on the house's side -- limbs, lanterns and leaves kept east of
  //  this line, about 0.5 m off the eaves, raggedly -- and its leaves kept out of the rock wall below its top)
  const pruneX = W.house.x1 + 0.7 / m, limbX = (dx) => Math.max(dx, pruneX + 0.3 / m - cx);
  // (the trunk: wide, flared into roots at the foot, ridged bark; it parts into big limbs at ~56)
  G2.fill(cx - 40, 0, cz - 40, cx + 40, TR.fork + 6, cz + 40, (x, y, z) => {
    const a = Math.atan2(z - cz, x - cx), d = Math.hypot(x - cx, z - cz), ridge = 1.6 * Math.sin(a * 7 + y * 0.08) + 1.2 * noise2(a * 3, y / 9, 30);
    const roots = y < 14 ? Math.max(0, Math.cos(a * 5 + 0.7)) ** 3 * (14 - y) * 1.6 : 0;
    return d < TR.trunkR + ridge + 9 * Math.exp(-y / 5) + roots - y * 0.03; },
    (x, y, z, i, j, k) => { const h = hash(i, j >> 1, k, 31); return h < 0.18 ? C.barkL : h < 0.5 ? C.bark2 : C.bark; });
  // (the roots running out over the lawn)
  for (let r = 0; r < 6; r++) { const a = r * 1.05 + 0.4, L = 26 + 10 * hash(r, 0, 0, 32);
    G2.line([cx + Math.cos(a) * 10, 3, cz + Math.sin(a) * 10], [cx + Math.cos(a) * L, -1, cz + Math.sin(a) * L], 5, 1.5, (x, y, z, i, j, k) => hash(i, j, k, 33) < 0.4 ? C.bark2 : C.bark); }
  // (the limbs: from the fork up and out, each to a cluster of leaves; the crown leans left, out over the parasol)
  // (second part: the crown lower and wider, as in the picture -- it reaches out over the parasol on the left)
  // (round 2: a wide flat crown read as a pancake -- now a dome, a little narrower and taller)
  const limbs = [[-90, 112, 18], [-56, 146, -30], [-22, 176, 22], [24, 182, -20], [66, 148, 16], [86, 116, -26], [10, 112, 56], [-46, 104, 48], [42, 106, -54], [-74, 100, -10], [0, 196, 0]];
  const tips = [];
  for (const [dx0, y, dz] of limbs) { const dx = limbX(dx0), mid = [cx + dx * 0.45, TR.fork + (y - TR.fork) * 0.45, cz + dz * 0.4], end = [cx + dx, y, cz + dz];
    G2.line([cx + dx * 0.05, TR.fork - 8, cz + dz * 0.05], mid, 8, 5, (x, yy, z, i, j, k) => hash(i, j, k, 34) < 0.3 ? C.bark2 : C.bark);
    G2.line(mid, end, 5, 2.5, (x, yy, z, i, j, k) => hash(i, j, k, 35) < 0.3 ? C.barkL : C.bark); tips.push(end); }
  // (the crown: lumpy masses of leaves round the limbs' ends and over the middle -- light greens on top, darker below)
  // (round 2: one smooth lump read as a cloud, not a tree -- the picture's crown is clumps with gaps between, light on their tops)
  const blobs = [];
  // (round 3: flat lumps stacked read as pancakes -- the picture's crown is round billows, each lit on its top)
  tips.forEach(([x, y, z], n) => { const r0 = 24 + 8 * hash(n, 0, 0, 36); blobs.push([x, y + 6, z, r0, r0 * 0.8]);
    for (let m = 0; m < 7; m++) { const a = hash(n, m, 2, 36) * 6.283, d = 16 + 16 * hash(n, m, 3, 36), r = 15 + 9 * hash(n, m, 5, 36);
      blobs.push([x + Math.cos(a) * d, y + 4 + 14 * (hash(n, m, 4, 36) - 0.3), z + Math.sin(a) * d, r, r * 0.82]); } });
  for (let m = 0; m < 12; m++) { const a = hash(m, 0, 7, 36) * 6.283, d = 46 * hash(m, 1, 7, 36), r = 24 + 10 * hash(m, 3, 7, 36); blobs.push([cx - 6 + Math.cos(a) * d, 140 + 50 * hash(m, 2, 7, 36), cz + Math.sin(a) * d, r, r * 0.85]); }
  const R = 150;
  yield* G4.fillSteps(cx - R, 64, cz - R, cx + R, TR.top, cz + R, (x, y, z) => {
    if (x < pruneX + 0.35 / m * noise2(y / 9, z / 9, 44) || (inRockWall(W, x, z) && y < 4.6 / m)) return false;
    const lump = 0.22 * (noise2(x / 14 + y / 30, z / 14, 37) - 0.5) + 0.12 * (hash(Math.floor(x / 4), Math.floor(y / 4), Math.floor(z / 4), 38) - 0.5);
    for (const [bx, by, bz, rh, rv] of blobs) { const q = ((x - bx) / rh) ** 2 + ((y - by) / rv) ** 2 + ((z - bz) / rh) ** 2; if (q < 1 + lump) return true; } return false; },
    (x, y, z, i, j, k) => { const h = hash(i, j, k, 39); let bq = 9, bt = 0;   // (light on each billow's top, dark under it)
      for (const [bx, by, bz, rh, rv] of blobs) { const q = ((x - bx) / rh) ** 2 + ((y - by) / rv) ** 2 + ((z - bz) / rh) ** 2; if (q < bq) { bq = q; bt = (y - by) / rv; } }
      return bt > 0.5 ? (h < 0.55 ? C.leafY : C.leaf2) : bt > 0.1 ? (h < 0.6 ? C.leaf2 : C.leaf) : bt < -0.45 ? (h < 0.6 ? C.leaf3 : C.leaf) : (h < 0.2 ? C.leaf2 : h > 0.8 ? C.leaf3 : C.leaf); });
  // (lanterns hung from the crown's underside, and little lights in it)
  const hangs = [[-62, 92, 32], [-30, 84, 50], [20, 86, 48], [56, 96, 30], [-70, 100, -20], [70, 90, -40]];
  for (const [dx, y, dz] of hangs) { const x = cx + limbX(dx), z = cz + dz;
    G05.box(x - 0.25, y + 3.5, z - 0.25, x + 0.25, y + 16, z + 0.25, C.iron);
    G05.box(x - 2.8, y + 3, z - 2.8, x + 2.8, y + 4, z + 2.8, C.timberD); G05.box(x - 2.8, y - 4.4, z - 2.8, x + 2.8, y - 3.4, z + 2.8, C.timberD);
    G05.box(x - 2.4, y - 3.4, z - 2.4, x + 2.4, y + 3, z + 2.4, (xx, yy, zz) => (Math.abs(Math.abs(xx - x) - 2.2) < 0.3 && Math.abs(Math.abs(zz - z) - 2.2) < 0.3) ? C.timberD : C.lamp);
    lights.push({ p: [x, y, z], c: [1, 0.7, 0.35], r: 40, k: 1.0 }); }
  for (let n = 0; n < 70; n++) { const a = hash(n, 0, 0, 40) * Math.PI * 2, d = 30 + 70 * hash(n, 1, 0, 40), y = 80 + 30 * hash(n, 2, 0, 40);
    if (cx + Math.cos(a) * d < pruneX) continue;
    G05.box(cx + Math.cos(a) * d - 0.5, y, cz + Math.sin(a) * d * 0.8 - 0.5, cx + Math.cos(a) * d + 0.5, y + 1, cz + Math.sin(a) * d * 0.8 + 0.5, C.bulb); }
  return { foot: { min: new THREE.Vector2(cx - 17, cz - 17), max: new THREE.Vector2(cx + 17, cz + 17) } };
}

// (behind the house, on the left: a rock face rising high, pines on top -- the house is tucked against it)
function makeCliff(G4, W) {
  // (keep the backdrop north of the ground edge; no cliff or pine occupies the north fence or its 1.2 m path)
  // (2026-11-08: the whole of it 120 units -- 4 m -- further back, the same shape: it began where the balconies now
  //  hang. Its face is 2.7 to 3.7 m off their rails)
  //  Seen from them it showed its flat underside over the cloud, so it now goes down to -220 like a rock standing up out of it)
  // (2026-11-08, user: "the rock outside the windows is too close, it blocks the view -- move it to the side": the whole
  //  of it D units -- about 10 m -- west, the same shape, so it stands off the hill's west end beside the house, not
  //  behind the first two rooms)
  const S = 120, D = 300;
  G4.fill(-420 - D, -220, -410 - S, -150 - D, 280, -250 - S, (x, y, z) => { const top = 80 + 120 * fbm((x + D) / 70, (z + S + 80) / 70, 50) - Math.max(0, x + D + 200) * 1.4, back = z + S < -266 - 30 * noise2((x + D) / 40, y / 40, 51);
    return back && y < top; }, (x, y, z, i, j, k) => { const h = hash(i, j, k, 52); return (j % 6 === 0 && h < 0.6) ? C.rockD : h < 0.12 ? C.moss : h < 0.5 ? C.rockP : C.stone; });
  for (let n = 0; n < 18; n++) { const x0 = -400 + 240 * hash(n, 0, 0, 53), x = x0 - D, z = -390 - S + 120 * hash(n, 1, 0, 53), top = 80 + 120 * fbm(x0 / 70, (z + S + 80) / 70, 50) - Math.max(0, x0 + 200) * 1.4;
    if (top < 40) continue; const h = 30 + 30 * hash(n, 2, 0, 53);
    G4.fill(x - 16, top - 4, z - 16, x + 16, top + h, z + 16, (xx, y, zz) => Math.hypot(xx - x, zz - z) < (1 - (y - top) / h) * 14 + 3 && ((y - top) % 10) < 7, (xx, y, zz, i, j, k) => hash(i, j, k, 54) < 0.4 ? C.pine2 : C.pine); }
}

// ======== second part (2026-11-06, user: "make the look I want first, then the frame rate") ========
// (step 3, redone by Claude: as on the plan concept. The rock wall at the back right, the waterfall coming down it in two
//  drops into a small pool, a winding stream with stones and flowers along both banks down to the main pond in the front
//  right corner, lilies on the pond, flush stepping stones where the walk crosses, and the deck standing out over the pond.
//  Round 2 (user: "the bridge and the deck are life size, the water is a bonsai"): all of it at the bridge's scale --
//  the stream 2 m wide, the pond 2.3 times the area, the fall 3.5 m down the back wall, cherry trees 4.8 m tall)
function* makePond(G1, G2, G05, W, lights, foot, split) {
  const C = SWAY_COLORS;
  const m = W.metersPerUnit, P = W.pond, B = W.basin, F = W.fall, R = W.rockWall, Y = W.waterY, T = W.stepping, D = W.deck;
  const X0 = 4.6 / m, X1 = 14.0 / m, Z0 = -7.2 / m, Z1 = 6.2 / m;   // (everything wet lies in here)
  // (the dark bed and the surface share the mask that opened the ground; the stream lighter, riffled at its edges.
  //  Round 2: the surface in whole blocks -- the water is three times what it was)
  yield* G2.fillSteps(X0, -0.6 / m, Z0, X1, -0.54 / m, Z1, (x, y, z) => inWater(W, x, z), C.mud);
  yield* G1.fillSteps(X0, Y - 1.2, Z0, X1, Y, Z1, (x, y, z) => inWater(W, x, z), (x, y, z, i, j, k) => {
    const n = fbm(x / 12, z / 12, 81), h = hash(i, 0, k, 82);
    if (pondQ(W, x, z) > 1 && poolQ(B, x, z) > 1) { const q = streamAt(x, z), e = q.d / streamHW(q.s), ripple = Math.sin(q.s / 5 + e * 3) > 0.7;
      return e > 0.8 && h < 0.35 ? C.foam : ripple && h < 0.5 ? C.waterL : h < 0.2 + 0.3 * e ? C.waterL : C.water; }
    return n > 0.64 && h < 0.4 ? C.waterP : n < 0.3 && h < 0.18 ? C.waterG : h < 0.16 ? C.waterL : C.water; });

  // (a rounded stone, set into the ground or the water: radius r, top h, a little lopsided)
  const rockC = (top) => (x, y, z, i, j, k) => y > top - 1.5 && hash(i, j, k, 84) < 0.35 ? C.moss : pick(hash(i >> 1, j >> 1, k >> 1, 85), C.stone, C.stone2, C.stoneD, C.rockP);
  const boulder = (x, z, r, h, seed, y0 = -6) => G1.fill(x - r - 1, y0, z - r - 1, x + r + 1, h + 1, z + r + 1, (xx, yy, zz) => {
    const a = Math.atan2(zz - z, xx - x), rr = r * (0.82 + 0.18 * Math.sin(a * 3 + seed));
    return ((xx - x) ** 2 + (zz - z) ** 2) / (rr * rr) + ((yy - y0) / (h - y0)) ** 2 < 1; }, rockC(h));
  // (a clump of flowers: a round bush, flower heads over it in two colours of a set)
  const clump = (x, z, s, cs) => {
    G1.fill(x - 6 * s, -0.6, z - 5 * s, x + 6 * s, 6 * s, z + 5 * s, (xx, y, zz) => ((xx - x) / (6 * s)) ** 2 + ((y - 0.4) / (5.5 * s)) ** 2 + ((zz - z) / (5 * s)) ** 2 < 1 && hash(Math.floor(xx), Math.floor(y), Math.floor(zz), 120) < 0.85,
      (xx, y, zz, i, j, k) => hash(i, j, k, 121) < 0.4 ? C.bush : (hash(i, j, k, 124) < 0.3 ? C.fern : C.bush2));
    for (let n = 0; n < 6; n++) { const a = hash(Math.round(x), n, Math.round(z), 122) * 6.283, d = (1.5 + 3 * hash(n, Math.round(x), 1, 122)) * s, hx = x + Math.cos(a) * d, hz = z + Math.sin(a) * d * 0.8, hy = 4.5 * s + 2 * hash(n, 2, Math.round(z), 122), r = (1.6 + 0.8 * hash(n, 3, 0, 122)) * s;
      G05.fill(hx - r, hy - r, hz - r, hx + r, hy + r, hz + r, (xx, y, zz) => Math.hypot(xx - hx, (y - hy) * 1.2, zz - hz) < r, (xx, y, zz, i, j, k) => hash(i, j, k, 123) < 0.7 ? cs[0] : cs[1]); } };
  const little = (x, z, c) => { const h = 1.5 + 2 * hash(Math.round(x), 4, Math.round(z), 125);
    G05.box(x - 0.25, -0.6, z - 0.25, x + 0.25, h, z + 0.25, C.vine); G05.box(x - 0.75, h, z - 0.75, x + 0.75, h + 1, z + 0.75, c); };
  // (a fern: fronds arching out from one root)
  const fern = (x, z, s) => { for (let n = 0; n < 6; n++) { const a = n * 1.05 + hash(Math.round(x), n, Math.round(z), 126) * 0.8, L = (7 + 4 * hash(n, Math.round(z), 0, 126)) * s;
    const mid = [x + Math.cos(a) * L * 0.45, 6 * s, z + Math.sin(a) * L * 0.45], end = [x + Math.cos(a) * L, 2.5 * s, z + Math.sin(a) * L];
    G1.line([x, 0, z], mid, 1.1, 0.9, C.fern); G1.line(mid, end, 0.9, 0.5, (xx, y, zz, i, j, k) => hash(i, j, k, 127) < 0.3 ? C.tuft2 : C.fern); } };
  const SETS = [[C.hyd1, C.hyd4], [C.blos, C.blosW], [C.hyd3, C.blos], [C.flW, C.flY], [C.hyd2, C.hyd4], [C.blos2, C.blos]];
  // (kept off: the water, the stones, the deck, the bridge, the wall, and the east and south paths)
  const keepOff = (x, z, pad) => inWater(W, x, z) || onStones(W, x, z, pad) || onDeck(W, x, z, pad) || onBridge(W, x, z, pad) || onLink(W, x, z, pad) || inRockWall(W, x, z, pad) || x + pad > 13.65 / m || z + pad > 5.95 / m;

  // ---- the rock wall along the back fence on the right: stacked, lopsided stone, highest by the fall (about 4.4 m),
  //  leaning back as it rises, low where it ends on the left
  const wallTop = (x) => { const xm = x * m, ramp = Math.min(1, Math.max(0, (xm - R.x0 * m) / 2.4)) ** 0.8;
    return (0.8 + ramp * (2.3 + 0.7 * fbm(xm * 1.1, 0, 300) + 0.9 * Math.exp(-(((xm - F.x * m) / 1.8) ** 2)))) / m; };
  // (the notch the water comes down: its floor is the upper lip near the back fence, a ledge at mid height, then open to the pool)
  const lip = F.z - 1.0 / m, ledge = F.z - 0.5 / m, inNotch = (x) => Math.abs(x - F.x) < F.w / 2;
  const notchFloor = (z) => z < lip ? F.top : z < ledge ? F.mid : -Infinity;
  yield* G2.fillSteps(R.x0, -8, R.z0, R.x1, 5.4 / m, R.z1, (x, y, z) => {
    const top = Math.max(wallTop(x), inNotch(x + 5) || inNotch(x - 5) ? F.top + 0.45 / m : 0);   // (the notch's sides stand above its lip)
    if (y > top + (fbm(x / 9, z / 9, 302) - 0.5) * 10) return false;
    const front = R.z1 - (1.3 * Math.min(1, Math.max(0, y / top)) ** 1.2) / m - (noise2(x / 7, y / 7, 301) * 0.3) / m;
    if (z > front) return false;
    if (inNotch(x)) return y < notchFloor(z);
    return true; }, (x, y, z, i, j, k) => y > wallTop(x) - 4 && hash(i >> 1, j, k >> 1, 303) < 0.55 ? C.moss : pick(hash(i >> 2, j >> 1, k >> 2, 304), C.stone, C.rockP, C.stone2, C.rockD, C.stoneD));
  // (water: a channel on top behind the lip, the upper sheet, water on the ledge, the lower sheet, foam where it lands;
  //  the sheets' edges ragged, as water spilling over stone)
  const sheet = (x, y, z, i, j, k) => { if (Math.abs(x - F.x) > F.w / 2 - 1 - 5 * noise2(y / 7, z / 5, 320)) return 0;
    const h = hash(i, j >> 2, k, 305) + 0.15 * Math.sin(y * 0.35 + i); return h < 0.22 ? C.foam : h < 0.62 ? C.fall : C.waterL; };
  const fx0 = F.x - F.w / 2 + 1, fx1 = F.x + F.w / 2 - 1;
  G1.box(fx0, F.top - 1, R.z0 + 0.3 / m, fx1, F.top + 0.4, lip, (x, y, z, i, j, k) => hash(i, j, k, 306) < 0.3 ? C.waterL : C.water);
  G1.box(fx0, F.mid, lip, fx1, F.top + 0.4, lip + 0.14 / m, sheet);
  G1.box(fx0, F.mid - 1, lip + 0.14 / m, fx1, F.mid + 0.4, ledge, (x, y, z, i, j, k) => hash(i, j, k, 307) < 0.45 ? C.foam : C.waterL);
  G1.box(fx0, Y, ledge, fx1, F.mid + 0.4, ledge + 0.14 / m, sheet);
  // (stones the lower drop breaks over at its sides, and foam spreading where it lands)
  for (const s of [-1, 1]) boulder(F.x + s * (F.w / 2 - 0.05 / m), ledge + 0.35 / m, 0.38 / m, 0.75 / m, s * 3);
  for (let n = 0; n < 70; n++) { yield; const x = F.x + (hash(n, 0, 0, 308) - 0.5) * F.w * 1.4, z = ledge + (0.15 + 0.9 * hash(n, 1, 0, 308)) / m, r = 0.8 + 1.8 * hash(n, 2, 0, 308);
    if (inWater(W, x, z)) G05.box(x - r, Y, z - r, x + r, Y + 0.5 + hash(n, 3, 0, 308), z + r, C.foam); }
  lights.push({ p: [F.x, F.mid, ledge + 6], c: [0.6, 0.8, 1], r: 46, k: 0.3 });
  // (on top of the wall: bushes and flowers hanging over its edge, and a few small trees, as on the plan)
  for (let n = 0; n < 40; n++) { yield; const x = R.x0 + 0.4 / m + (R.x1 - R.x0 - 0.8 / m) * hash(n, 0, 0, 309), z = R.z0 + (0.3 + 0.7 * hash(n, 1, 0, 309)) / m;
    if (inNotch(x) || inNotch(x + 10) || inNotch(x - 10)) continue;
    const s = 1.2 + 0.8 * hash(n, 2, 0, 309), y0 = wallTop(x) - 4;
    G1.fill(x - 7 * s, y0, z - 6 * s, x + 7 * s, y0 + 8 * s, z + 6 * s, (xx, y, zz) => ((xx - x) / (7 * s)) ** 2 + ((y - y0) / (8 * s)) ** 2 + ((zz - z) / (6 * s)) ** 2 < 1 && hash(Math.floor(xx), Math.floor(y), Math.floor(zz), 310) < 0.85,
      (xx, y, zz, i, j, k) => hash(i, j, k, 311) < 0.2 ? pick(hash(i, j, k, 312), C.blos, C.hyd1, C.blosW) : (hash(i, j, k, 313) < 0.5 ? C.bush : C.leaf3)); }
  for (const xm of [9.3, 13.6, 14.7]) { yield; const x = xm / m, z = R.z0 + 0.5 / m, y0 = wallTop(x) - 6, h = 1.3 / m;
    G1.line([x, y0, z], [x + 3, y0 + h * 0.6, z], 3, 2, C.bark);
    G2.fill(x - 0.9 / m, y0 + h * 0.4, z - 0.9 / m, x + 0.9 / m, y0 + h * 1.4, z + 0.9 / m, (xx, y, zz) => Math.hypot(xx - x, (y - y0 - h * 0.85) * 1.3, zz - z) < 0.8 / m + 4 * (noise2(xx / 6, zz / 6 + y / 6, 315) - 0.5),
      (xx, y, zz, i, j, k) => y > y0 + h * 0.95 && hash(i, j, k, 316) < 0.5 ? C.leaf2 : hash(i, j, k, 317) < 0.6 ? C.leaf : C.leaf3); }

  // (big rounded boulders along the wall's foot and its top, so it reads as heaped rock, not a cut block)
  for (let n = 0; n < 24; n++) { yield; const x = R.x0 + 0.3 / m + (R.x1 - R.x0 - 0.5 / m) * (n + hash(n, 0, 0, 314) * 0.6) / 24, top = n % 2;
    if (Math.abs(x - F.x) < F.w / 2 + 10) continue;
    const z = top ? R.z0 + (0.6 + 0.6 * hash(n, 1, 0, 314)) / m : R.z1 - 0.5 / m, r = (top ? 14 : 11) + 8 * hash(n, 2, 0, 314);
    if (poolQ(B, x, z + r) < 1.2) continue;
    boulder(x, z, r, (top ? wallTop(x) * 0.8 : 24) + 18 * hash(n, 3, 0, 314), n * 1.7); }
  // ---- the pool and the pond: stones round their banks, some big ones out into the water (open where the stream
  //  comes in and goes out, and under the deck), lilies and lotus on the water
  const bankPt = (pool, a, pond) => { const ex = Math.cos(a) * pool.rx, ez = Math.sin(a) * pool.rz, b = Math.atan2(ez, ex);
    const f = Math.sqrt(pond ? 0.84 + 0.09 * Math.sin(b * 3 + 1) + 0.07 * Math.sin(b * 5 + 2.3) : 0.94 + 0.06 * Math.sin(b * 3 + 1)); return [pool.x + ex * f, pool.z + ez * f]; };
  for (const pool of [B, P]) { yield; const pond = pool === P;
    for (let a = 0, n = 0; a < Math.PI * 2; a += pond ? 0.07 : 0.15, n++) {
      const big = pond && hash(n, 4, 0, 83) < 0.12, r = big ? 12 + 5 * hash(n, 5, 0, 83) : 5 + 5 * hash(n, 1, 0, 83);
      const [bx, bz] = bankPt(pool, a, pond), x = bx + Math.cos(a) * r * (big ? -0.1 : 0.35), z = bz + Math.sin(a) * r * (big ? -0.1 : 0.35);
      if (inStream(x, z) || inStream(x + Math.cos(a) * 8, z + Math.sin(a) * 8) || onDeck(W, x, z, r + 2) || inRockWall(W, x, z) || (!pond && inNotch(x) && z < pool.z)) continue;
      if (x + r > 13.65 / m || z + r > 5.95 / m || onLink(W, x, z, r)) continue;
      if (!big && hash(n, 7, 0, 83) < 0.45) continue;   // (round 3: the ring of small stones read as bare -- fewer, green between them)
      boulder(x, z, r, (big ? 8 + 10 * hash(n, 6, 0, 83) : 2 + 8 * hash(n, 3, 0, 83)), a * 7);
    }
    for (let n = 0; n < (pond ? 46 : 8); n++) {
      const a = hash(n, 0, 0, 87) * 6.283, d = Math.sqrt(hash(n, 1, 0, 87)) * 0.8;
      const x = pool.x + Math.cos(a) * pool.rx * d, z = pool.z + Math.sin(a) * pool.rz * d, r = 2.4 + 2.4 * hash(n, 2, 0, 87);
      if (onDeck(W, x, z, r) || !inWater(W, x, z) || (!pond && z < pool.z - pool.rz * 0.3)) continue;
      G05.fill(x - r, Y, z - r, x + r, Y + 0.5, z + r, (xx, yy, zz) => Math.hypot(xx - x, zz - z) < r && Math.abs(Math.atan2(zz - z, xx - x) - a) > 0.35, C.lily);
      if (hash(n, 3, 0, 87) < 0.4) { G05.box(x - 1, Y + 0.5, z - 1, x + 1, Y + 2.5, z + 1, C.lotus); G05.box(x - 0.5, Y + 2.5, z - 0.5, x + 0.5, Y + 3, z + 0.5, C.lotusW); }
    }
  }

  // ---- along the stream: stones on both banks, flowers and ferns behind them, stones in the water
  const P_ = STREAM.pts, at = (s) => { let n = 1; while (n < P_.length - 1 && P_[n].s < s) n++;
    const a = P_[n - 1], b = P_[n], t = (s - a.s) / ((b.s - a.s) || 1), dx = b.x - a.x, dz = b.z - a.z, l = Math.hypot(dx, dz) || 1;
    return { x: a.x + dx * t, z: a.z + dz * t, nx: -dz / l, nz: dx / l }; };
  for (let s = 0, n = 0; s < STREAM.L; s += 0.22 / m, n++) { yield;
    const p = at(s), hw = streamHW(s);
    for (const side of [-1, 1]) {
      const h1 = hash(n, side + 1, 0, 130), h2 = hash(n, side + 3, 0, 130), r = 5 + 6.5 * h1, off = hw + r * 0.4 + 1;
      const x = p.x + p.nx * side * off, z = p.z + p.nz * side * off;
      if (h2 < 0.6 && !keepOff(x, z, 0.25 / m) && pondQ(W, x, z) > 1.1 && poolQ(B, x, z) > 1.2) boulder(x, z, r, 3 + 10 * h2, n + side);
      // (behind the stones: a clump of flowers, a fern, or little flowers)
      const fo = hw + (0.65 + 0.6 * hash(n, side + 5, 0, 131)) / m, fxx = p.x + p.nx * side * fo, fzz = p.z + p.nz * side * fo;
      if (keepOff(fxx, fzz, 0.4 / m) || pondQ(W, fxx, fzz) < 1.3 || poolQ(B, fxx, fzz) < 1.4 || inStream(fxx, fzz + 10) || inStream(fxx + 10, fzz) || inStream(fxx - 10, fzz) || inStream(fxx, fzz - 10)) continue;
      const kind = (n + (side > 0 ? 0 : 1)) % 3;
      if (kind === 0) clump(fxx, fzz, 1.2 + 0.5 * hash(n, side + 7, 0, 131), SETS[(n + side + 6) % SETS.length]);
      else if (kind === 1) fern(fxx, fzz, 1.1 + 0.5 * hash(n, side + 8, 0, 131));
      else for (let q = 0; q < 4; q++) little(fxx + (hash(n, q, side, 132) - 0.5) * 12, fzz + (hash(n, q, side + 2, 132) - 0.5) * 12, pick(hash(n, q, side, 133), C.flW, C.flY, C.blos, C.hyd1, C.flR));
    }
    if (n % 4 === 2 && !onStones(W, p.x, p.z, 0.5 / m) && !onBridge(W, p.x, p.z, 0.3 / m)) {   // (a stone in the water, the stream going round it)
      const side = hash(n, 9, 0, 134) < 0.5 ? -1 : 1, o = hw * (0.3 + 0.35 * hash(n, 12, 0, 134)), x = p.x + p.nx * side * o, z = p.z + p.nz * side * o;
      if (pondQ(W, x, z) > 1.1 && poolQ(B, x, z) > 1.1) { boulder(x, z, 3 + 3 * hash(n, 10, 0, 134), 1 + 3 * hash(n, 11, 0, 134), n); G05.box(x - 5, Y, z - 5, x + 5, Y + 0.5, z + 5, (xx, y, zz, i, j, k) => hash(i, 0, k, 135) < 0.35 ? C.foam : 0); }
    }
  }

  // ---- round 3 (user: "the banks are bare -- a ring of small stones and a few flowers"): heaps of big round stones with
  //  bushes and small trees between them where the plan has them, and the water's edge green all along.
  //  Kept off: where people walk -- the lawn, the south and east paths, the way over the stones, the way to the deck.
  const walkOff = (x, z, pad) => { const xm = x * m, zm = z * m, p = pad * m;
    return xm + p > 13.62 || zm + p > 5.92 || (xm - p < 4.85 && zm + p > -1.1 && zm - p < 2) || (xm + p > 4.8 && xm - p < 9.75 && zm + p > -3.35 && zm - p < -1.6) ||
      onLink(W, x, z, pad + 0.15 / m) || onDeck(W, x, z, pad + 2) || onBridge(W, x, z, pad + 2) || onStones(W, x, z, pad + 2); };
  const clip = (b) => [b[0], b[1], Math.min(b[2], 13.62 / m), Math.min(b[3], 5.92 / m)];
  // (yMin: by a path the crown is kept above head height, 1.95 m, and the tree made taller to suit)
  const smallTree = (x, z, h, seed, yMin = 0) => {
    const lx = (hash(seed, 0, 0, 170) - 0.5) * 0.3 / m, top = [x + lx, h * 0.62, z];
    G1.line([x, -0.6, z], top, 0.1 / m, 0.07 / m, (xx, y, zz, i, j, k) => hash(i, j >> 2, k, 171) < 0.3 ? C.bark2 : C.bark);
    const lumps = [[x + lx, h - 0.6 / m, z, 0.62 / m]];
    for (let q = 0; q < 3; q++) { const a = (q + hash(seed, q, 1, 170) * 0.6) * 2.09; lumps.push([x + lx + Math.cos(a) * 0.5 / m, h - (0.85 + 0.35 * hash(seed, q, 2, 170)) / m, z + Math.sin(a) * 0.5 / m, (0.38 + 0.12 * hash(seed, q, 3, 170)) / m]); }
    for (const L of lumps) L[1] = Math.max(L[1], yMin + 0.3 / m);
    for (const L of lumps.slice(1)) G1.line([x, h * 0.5, z], [L[0], L[1], L[2]], 0.05 / m, 0.04 / m, C.bark);
    const R = 1.4 / m;
    G2.fill(x + lx - R, Math.max(h * 0.45, yMin), z - R, x + lx + R, h + 2, z + R, (xx, y, zz) => { const lump = 0.3 * (noise2(xx / 9 + y / 13, zz / 9, 172 + seed) - 0.5);
      return lumps.some(([bx, by, bz, r]) => ((xx - bx) ** 2 + ((y - by) * 1.15) ** 2 + (zz - bz) ** 2) / (r * r) < 1 + lump); },
      (xx, y, zz, i, j, k) => { const hh = hash(i, j, k, 173); return y > h - 0.45 / m ? (hh < 0.5 ? C.leaf2 : C.leaf) : y < h - 1.2 / m ? (hh < 0.6 ? C.leaf3 : C.leaf) : (hh < 0.15 ? C.leaf2 : hh > 0.8 ? C.leaf3 : C.leaf); });
    foot.push(clip([x - 0.2 / m, z - 0.2 / m, x + 0.2 / m, z + 0.2 / m])); };
  W.heaps.forEach(([xm, zm, s, tree], n) => {
    const x = xm / m, z = zm / m;
    // (the stones: four to six, big and round, some out in the water)
    const cnt = 4 + Math.floor(3 * hash(n, 0, 0, 175));
    for (let q = 0; q < cnt; q++) { const a = hash(n, q, 1, 175) * 6.283, d = (0.1 + 0.6 * hash(n, q, 2, 175)) * s / m, r = (0.3 + 0.35 * hash(n, q, 3, 175)) * s / m;
      const bx = x + Math.cos(a) * d, bz = z + Math.sin(a) * d, bh = r * (0.9 + 0.9 * hash(n, q, 4, 175));
      if (walkOff(bx, bz, r)) continue;
      boulder(bx, bz, r, bh, n * 3 + q);
      if (!inWater(W, bx, bz) && r > 0.22 / m) foot.push(clip([bx - r * 0.8, bz - r * 0.8, bx + r * 0.8, bz + r * 0.8])); }
    // (bushes between and behind them, a few with flowers in them)
    for (let q = 0; q < 4 + Math.floor(3 * hash(n, 0, 1, 176)); q++) { const a = hash(n, q, 1, 176) * 6.283, d = (0.25 + 0.6 * hash(n, q, 2, 176)) * s / m;
      const bx = x + Math.cos(a) * d, bz = z + Math.sin(a) * d, r = (0.32 + 0.25 * hash(n, q, 3, 176)) * s / m, bh = (0.45 + 0.45 * hash(n, q, 4, 176)) * s / m;
      if (inWater(W, bx, bz) || walkOff(bx, bz, r)) continue;
      const fl = hash(n, q, 5, 176) < 0.4 ? pick(hash(n, q, 6, 176), C.blos, C.hyd1, C.flW, C.hyd3) : 0;
      G1.fill(bx - r, -0.6, bz - r, bx + r, bh, bz + r, (xx, y, zz) => ((xx - bx) / r) ** 2 + (y / bh) ** 2 + ((zz - bz) / r) ** 2 < 1 + 0.25 * (noise2(xx / 5, zz / 5 + y / 5, 177) - 0.5) && !inWater(W, xx, zz),
        (xx, y, zz, i, j, k) => { const hh = hash(i, j, k, 178); return fl && y > bh * 0.55 && hh < 0.22 ? fl : y > bh * 0.6 ? (hh < 0.5 ? C.bush2 : C.bush) : hh < 0.5 ? C.leaf3 : C.bush; });
      if (!fl && hash(n, q, 7, 176) < 0.35) fern(bx + r * 0.6, bz, 0.9); }
    if (tree) { for (let q = 0; q < 6; q++) { const a = hash(n, q, 0, 179) * 6.283, d = (0.2 + 0.25 * q / 5) * s / m, tx = x + Math.cos(a) * d, tz = z + Math.sin(a) * d;
      if (keepOff(tx, tz, 0.35 / m) || walkOff(tx, tz, 0.3 / m)) continue;
      const byPath = walkOff(tx, tz, 1.05 / m);
      smallTree(tx, tz, ((byPath ? 3.0 : 2.3) + 0.6 * hash(n, 1, 9, 179)) / m, n, byPath ? 1.95 / m : 0); break; } }
  });
  // (the water's edge green: low grass and fern-green blocks all along the banks, between the stones)
  for (let x = X0; x < X1; x += 2) for (let z = Z0; z < Z1; z += 2) { yield;
    const cx = x + 1, cz = z + 1; if (inWater(W, cx, cz)) continue;
    let near = pondQ(W, cx, cz) < 1.3 || poolQ(B, cx, cz) < 1.35;
    if (!near && cx > STREAM.x0 && cx < STREAM.x1 && cz > STREAM.z0 && cz < STREAM.z1) { const q = streamAt(cx, cz); near = q.d < streamHW(q.s) + 0.45 / m; }
    const h = hash(Math.floor(x / 2), 3, Math.floor(z / 2), 180);
    if (!near || h > 0.62 || keepOff(cx, cz, 1) || (cx * m < 4.85 && cz * m > -1.1 && cz * m < 2)) continue;
    const tall = 1 + Math.floor(hash(Math.floor(x / 2), 4, Math.floor(z / 2), 180) * 4);
    G1.box(x, 0, z, x + 2, tall, z + 2, (xx, y, zz, i, j, k) => pick(hash(i, j, k, 181), C.fern, C.tuft2, C.tuft, C.bush, C.leaf3, C.fern));
  }

  // ---- cherry trees, as in Minecraft: a trunk bending up, parting into limbs, a broad crown of pink with a flat
  //  underside about 3 m up and blossom hanging from its edge; fallen petals round the foot. About 4.8 m tall.
  for (const [xm, zm, lean] of W.sakura) { yield;
    const C = STILL_COLORS;
    const x = xm / m, z = zm / m, l = lean / m, p1 = [x + l * 0.2, 1.3 / m, z + 0.05 / m], p2 = [x + l * 0.65, 2.55 / m, z - 0.1 / m];
    G1.line([x, -0.6, z], p1, 0.24 / m, 0.19 / m, (xx, y, zz, i, j, k) => hash(i, j >> 2, k, 143) < 0.3 ? C.bark2 : C.bark);
    G1.line(p1, p2, 0.19 / m, 0.14 / m, (xx, y, zz, i, j, k) => hash(i, j >> 2, k, 143) < 0.3 ? C.bark2 : C.bark);
    const blobs = [[x + l * 0.45, 3.7 / m, z - 0.1 / m, 1.6 / m, 0.75 / m], [x + l * 1.45, 3.4 / m, z + 0.65 / m, 1.15 / m, 0.6 / m], [x - l * 0.5, 3.5 / m, z - 0.8 / m, 1.1 / m, 0.62 / m],
      [x + l * 0.3, 4.2 / m, z + 0.5 / m, 1.0 / m, 0.6 / m], [x + l * 1.0, 3.9 / m, z - 1.1 / m, 0.95 / m, 0.55 / m], [x - l * 0.6, 3.8 / m, z + 0.9 / m, 0.9 / m, 0.5 / m]];
    for (const [bx, by, bz] of blobs.slice(1)) G1.line(p2, [bx, by - 0.3 / m, bz], 0.11 / m, 0.06 / m, C.bark);
    const bottom = 3.0 / m, R2 = 2.6 / m;
    G2.fill(x - R2 + l * 0.45, 2.1 / m, z - R2, x + R2 + l * 0.45, 5.0 / m, z + R2, (xx, y, zz) => {
      let qh = 9, inside = false; const lump = 0.55 * (noise2(xx / 16 + y / 22, zz / 16, 144) - 0.5) + 0.2 * (hash(Math.floor(xx / 8), Math.floor(y / 8), Math.floor(zz / 8), 148) - 0.5);
      for (const [bx, by, bz, rh, rv] of blobs) { const q = ((xx - bx) / rh) ** 2 + ((zz - bz) / rh) ** 2; qh = Math.min(qh, q); if (q + ((y - by) / rv) ** 2 < 1 + lump) inside = true; }
      return y >= bottom && inside; },
      (xx, y, zz, i, j, k) => { const h = hash(i, j, k, 146); return y > 4.1 / m ? (h < 0.55 ? C.blosW : C.blos) : (h < 0.25 ? C.blosW : h < 0.75 ? C.blos : C.blos2); });
    // (hanging blossom: strands of different lengths near the crown's edge. Round 3, user: "some strands hang in the air,
    //  not joined to the crown" -- each one now starts from the lowest block of the crown above it, so it always hangs from it)
    for (let ci = Math.floor((x - R2 + l * 0.45) / 2); ci <= Math.ceil((x + R2 + l * 0.45) / 2); ci++) for (let ck = Math.floor((z - R2) / 2); ck <= Math.ceil((z + R2) / 2); ck++) {
      const cx = (ci + 0.5) * 2, cz = (ck + 0.5) * 2, hh = hash(ci, 0, ck, 145); if (hh >= 0.32) continue;
      let qh = 9; for (const [bx, , bz, rh] of blobs) qh = Math.min(qh, ((cx - bx) / rh) ** 2 + ((cz - bz) / rh) ** 2);
      if (qh < 0.5 || qh > 0.95) continue;
      let low = null; for (let j = Math.floor(bottom / 2); j < Math.ceil(5.0 / m / 2); j++) if (G2.get(ci, j, ck)) { low = j; break; }
      if (low === null) continue;
      const len = Math.max(1, Math.round((0.1 + 0.7 * hash(ci, 1, ck, 145) ** 2) / m / 2));
      // (2026-11-07: the strands swing from the crown's underside, the longest (0.8 m) the most; the crown stays still)
      const HC = hangColors(bottom, 0.8 / m, ['blos', 'blos2']);
      for (let t = 1; t <= len; t++) G2.set(ci, low - t, ck, hash(ci, low - t, ck, 146) < 0.6 ? HC.blos : HC.blos2); }
    for (let n = 0; n < 160; n++) { const a = hash(n, 0, Math.round(x), 147) * 6.283, d = Math.sqrt(hash(n, 1, Math.round(z), 147)) * 2.3 / m, px = x + l * 0.45 + Math.cos(a) * d, pz = z + Math.sin(a) * d;
      if (keepOff(px, pz, 2) || pondQ(W, px, pz) < 1.05) continue;
      G05.box(px - 0.75, -0.5, pz - 0.75, px + 0.75, 0.5, pz + 0.75, hash(n, 2, 0, 147) < 0.5 ? C.blos : C.blosW); }
    foot.push([x - 0.3 / m + Math.min(0, l * 0.2), z - 0.3 / m, x + 0.3 / m + Math.max(0, l * 0.2), z + 0.3 / m]); }

  // ---- the flush stones across the stream, east-west, top at 0
  for (let n = 0; n < T.count; n++) { yield; const x = T.x0 + n * (T.depth + T.gap);
    G05.box(x, Y - 1, Math.floor(T.z0 / G05.s) * G05.s, x + T.depth, 0, Math.ceil(T.z1 / G05.s) * G05.s,
      (xx, y, zz, i, j, k) => pick(hash(i >> 2, j, k >> 2, 90), C.stone, C.stone2)); }

  // ---- the deck: planks flush with the grass. Round 4: a landing right where the bridge comes down on the east bank,
  //  and from it the deck out over the pond; posts down into the water, rails round the deck but where the landing joins
  //  it, a lantern each side of that and on the outer corners; benches along the south rail (facing north) and the west
  //  rail (facing east) -- about five sitting, room for four or five more standing in the middle
  G05.box(D.lx0, -1, D.lz0, D.x1, 0, D.z0, (x, y, z) => (z - D.lz0 < 1 || x - D.lx0 < 1 || D.x1 - x < 1) ? C.plankD : (Math.floor((x - D.lx0) / 3.4) % 2 ? C.plank : C.plank2));
  G05.box(D.x0, -1, D.z0, D.x1, 0, D.z1, (x, y, z, i, j, k) => (D.z1 - z < 1 || x - D.x0 < 1 || D.x1 - x < 1 || (z - D.z0 < 1 && x < D.in0)) ? C.plankD : (Math.floor((z - D.z0) / 3.4) % 2 ? C.plank : C.plank2));
  const posts = [[D.in0, D.z0], [D.x1, D.z0]];
  for (let x = D.x0; x <= D.x1 + 0.1; x += (D.x1 - D.x0) / 3) { yield; posts.push([x, D.z1]); if (x < D.in0 - 2) posts.push([x, D.z0]); }
  for (let z = D.z0 + (D.z1 - D.z0) / 4; z < D.z1 - 1; z += (D.z1 - D.z0) / 4) posts.push([D.x0, z], [D.x1, z]);
  for (const [x, z] of posts) { yield; const px = Math.min(Math.max(x, D.x0 + 1), D.x1 - 1), pz = Math.min(Math.max(z, D.z0 + 1), D.z1 - 1);
    G05.box(px - 1, -0.6 / m, pz - 1, px + 1, D.rail + 1, pz + 1, C.timberD); }
  for (const y of [D.rail - 1.5, D.rail * 0.5]) { yield;
    G05.box(D.x0, y, D.z0, D.in0, y + 1.5, D.z0 + 1.2, C.fence);
    G05.box(D.x0, y, D.z1 - 1.2, D.x1, y + 1.5, D.z1, C.fence);
    G05.box(D.x0, y, D.z0, D.x0 + 1.2, y + 1.5, D.z1, C.fence); G05.box(D.x1 - 1.2, y, D.z0, D.x1, y + 1.5, D.z1, C.fence); }
  for (const x of [D.in0, D.x1]) lanternAt(G05, Math.min(Math.max(x, D.x0 + 1), D.x1 - 1), D.rail + 4.5, D.z0 + 1, lights, 0.55, 0.85);
  lanternAt(G05, D.x0 + 1, D.rail + 4.5, D.z1 - 1, lights, 0.55, 0.85); lanternAt(G05, D.x1 - 1, D.rail + 4.5, D.z1 - 1, lights, 0.55, 0.85);
  // (the south bench: seat 0.45 m, back to the south rail, looking north up the stream to the bridge and the fall; its
  //  footprint ends on the deck's south edge -- the page finds it so)
  //  (2026-11-07: the deck moved out over the water, the second bench now on the east -- the bank -- side, looking west
  //  over the pond to the house and the lawn; the two meet in the south-east corner)
  //  (2026-11-07, user: "two loungers on the deck, as on the plan". The south bench gone -- the loungers lie where one
  //  sat looking north; the east bench now runs to the south rail)
  const ex0 = D.x1 - 0.55 / m, ex1 = D.x1 - 0.15 / m, ez0 = D.z0 + 0.9 / m, ez1 = D.z1 - 0.15 / m;
  for (const z of [ez0 + 1, (ez0 + ez1) / 2, ez1 - 2]) G05.box(ex0 + 1, 0, z, ex1 - 1, 13, z + 1, C.fenceD);
  G05.box(ex0, 12, ez0, ex1, 13.5, ez1, C.plank); G05.box(ex1 - 1.2, 13.5, ez0, ex1, 26, ez1, (x, y) => Math.floor(y) % 4 < 2 ? C.plank2 : 0);
  D.benches = [{ x0: ex0, z0: ez0, x1: D.x1, z1: ez1, face: 'west', seatY: 13.5 }];
  // (the two loungers: 1.77 m long, their backs raised at the east end -- lying on them one looks west over the pond to
  //  the house; a little table between their heads with a lantern and two cups. Seat 0.31 m, as the old ones)
  D.loungers = [];
  for (const zm of [2.75, 3.75]) { yield; const x0 = 9.95 / m, x1 = x0 + 52, z0 = zm / m - 10, z1 = zm / m + 10;
    split.begin();
    for (const fx of [x0 + 1, x1 - 3]) for (const fz of [z0 + 1, z1 - 2]) G05.box(fx, 0, fz, fx + 1, 6, fz + 1, C.fenceD);
    G05.box(x0, 6, z0, x1, 7, z1, C.fence); G05.box(x0 + 1, 7, z0 + 1, x1 - 14, 9, z1 - 1, (x, y, z, i, j) => j % 4 < 2 ? C.cream : C.cream2);
    for (let t = 0; t < 16; t++) { const yy = 7 + t * 1.15, xx = x1 - 14 + t * 0.6;   // (the back: rising and leaning back)
      G05.box(xx - 1, yy, z0, xx + 1, yy + 1.2, z1, t < 1 ? C.fence : (t % 4 === 0 ? C.cream2 : C.cream)); G05.box(xx + 0.6, yy - 0.6, z0, xx + 1.6, yy + 1, z0 + 1, C.fence); G05.box(xx + 0.6, yy - 0.6, z1 - 1, xx + 1.6, yy + 1, z1, C.fence); }
    G05.box(x1 - 10, 17, zm / m - 4, x1 - 7, 20, zm / m + 4, C.pillow);
    const lie = { x0, z0, x1, z1, head: 'east', seatY: 9 };
    D.loungers.push(lie);
    split.end('lounger-' + D.loungers.length, '躺椅 ' + D.loungers.length, [x0, z0, x1, z1], 0, { lie }); }
  const tx = 11.86 / m, tz = 3.25 / m;
  split.begin();
  G05.box(tx - 4, 12, tz - 4, tx + 4, 13.5, tz + 4, C.fence); for (const [a, b] of [[-3.5, -3.5], [2.5, -3.5], [-3.5, 2.5], [2.5, 2.5]]) G05.box(tx + a, 0, tz + b, tx + a + 1, 12, tz + b + 1, C.fenceD);
  lanternAt(G05, tx - 1, 17, tz - 1, lights, 0.55, 0.8);
  for (const c of [[2, 1.8], [2, -2.2]]) G05.box(tx + c[0] - 0.8, 13.5, tz + c[1] - 0.8, tx + c[0] + 0.8, 15, tz + c[1] + 0.8, C.china);
  split.end('deck-table', '水边小桌', [tx - 4, tz - 4, tx + 4, tz + 4], 0);
  // (the pavers: off the bridge's east end and down the bank to the deck's way in; and the two paths of W.paths)
  for (const path of [W.deckPath, ...W.paths]) { yield; const DP = path.map(([x, z]) => [x / m, z / m]);
    for (let n = 1; n < DP.length; n++) { const [ax, az] = DP[n - 1], [bx, bz] = DP[n], L = Math.hypot(bx - ax, bz - az), cnt = Math.max(1, Math.round(L / 13));
      for (let q = n === 1 ? 0 : 1; q <= cnt; q++) { const t = q / cnt, px = ax + (bx - ax) * t, pz = az + (bz - az) * t, h = hash(n, q, 0, 160);
        const w = 14 + 4 * h, d = 10 + 3 * hash(n, q, 1, 160), a = (h - 0.5) * 0.6;
        G1.fill(px - 12, -0.6, pz - 12, px + 12, 0.4, pz + 12, (xx, yy, zz) => { const u = (xx - px) * Math.cos(a) + (zz - pz) * Math.sin(a), v = -(xx - px) * Math.sin(a) + (zz - pz) * Math.cos(a);
          return Math.abs(u) < w / 2 && Math.abs(v) < d / 2 && !(Math.abs(u) > w / 2 - 1.2 && Math.abs(v) > d / 2 - 1.2) && !inWater(W, xx, zz) && !onDeck(W, xx, zz); },
          (xx, yy, zz, i, j, k) => pick(hash(i >> 1, 0, k >> 1, 161), C.stone, C.stone, C.stone2)); } } }
  for (const [x, z] of [[D.x0 + 4, D.z0 + 4]]) { yield; const C = POT_COLORS.get(4.5); G05.box(x - 2.5, 0, z - 2.5, x + 2.5, 4.5, z + 2.5, C.pot);
    G05.fill(x - 3.5, 4.5, z - 3.5, x + 3.5, 10, z + 3.5, (xx, y, zz) => Math.hypot(xx - x, (y - 5.5) * 0.9, zz - z) < 3.6, (xx, y, zz, i, j, k) => hash(i, j, k, 136) < 0.4 ? pick(hash(i, j, k, 137), C.blos, C.hyd1, C.flW) : C.bush2); }

  // ---- what is walked round: the wall, the pool, the stream in bands (left open where the stones cross), the pond
  //  round the deck, the deck's rails and bench, the bridge
  const pad = 0.12 / m, bands = [];
  for (let z = T.z1; z < Math.min(STREAM.z1, P.z - P.rz); z += 0.4 / m) bands.push([z, z + 0.4 / m]);
  for (let z = T.z0; z > Math.max(STREAM.z0, B.z + B.rz * 0.5); z -= 0.4 / m) bands.push([z - 0.4 / m, z]);
  for (const [z0, z1] of bands) { yield; let lo = Infinity, hi = -Infinity;
    for (let z = z0; z <= z1; z += (z1 - z0) / 4) for (let x = STREAM.x0; x <= STREAM.x1; x += 1) if (inStream(x, z)) { lo = Math.min(lo, x); hi = Math.max(hi, x); }
    if (lo < hi) foot.push(Object.assign([lo - pad, z0, hi + pad, z1], { water: true })); }
  // (the pond in two boxes, a long one and a tall one, so its west tip does not reach into the lawn; none past the south path's edge)
  const PS = Math.min(P.z + P.rz + pad, 5.95 / m);
  // (water: marked, so standAt can test the water itself rather than these boxes)
  const wet = (b) => Object.assign(b, { water: true });
  foot.push([R.x0, R.z0, R.x1, R.z1], wet([B.x - B.rx - pad, B.z - B.rz - pad, B.x + B.rx + pad, B.z + B.rz + pad]),
    wet([P.x - P.rx * 0.75, P.z - P.rz - pad, D.x0, PS]), wet([P.x - P.rx - pad, P.z - P.rz * 0.62, D.x0, P.z + P.rz * 0.62]),
    wet([D.x0, P.z - P.rz - pad, D.in0, D.z0]),   // (2026-11-07: the water between the bridge and the deck, now the deck is out over the pond)
    [D.x0, D.z1 - 1.5, D.x1, PS],
    // (open where the landing joins it. The east side stops where the south one starts: overlapping there left someone
    //  coming from the east path stuck at their corners, and side by side they slipped through the crack between them)
    [D.x0, D.z0, D.in0, D.z0 + 1.5], [D.x0, D.z0 + 1.5, D.x0 + 1.5, D.z1 - 1.5], [D.x1 - 1.5, D.z0 + 1.5, D.x1, D.z1 - 1.5],
    [ex0, ez0, D.x1, ez1], [D.x0 + 1.5, D.z0 + 1.5, D.x0 + 6.5, D.z0 + 6.5]);   // (the rails, the bench, the pot of flowers)
  // (the bridge is walked round by the people, who keep their feet at 0; standAt lets one onto it)
  const BR = W.bridge; foot.push(Object.assign([Math.min(BR.a[0], BR.b[0]), Math.min(BR.a[1], BR.b[1]) - BR.w / 2, Math.max(BR.a[0], BR.b[0]), Math.max(BR.a[1], BR.b[1]) + BR.w / 2], { bridge: true }));
}
// (the bridge: an arched wooden footbridge across the pond, planks across it, posts and two rails each side, a lantern on
//  each end post. For looking at for now -- the walking keeps the floor at 0, so no one goes up on it yet)
function makeBridge(G05, W, lights) {
  const B = W.bridge, ax = B.a[0], az = B.a[1], dx = B.b[0] - ax, dz = B.b[1] - az, L = Math.hypot(dx, dz), ux = dx / L, uz = dz / L, hw = B.w / 2;
  const deck = (u) => bridgeY(B, u, L);
  const xs = [ax, ax + dx], zs = [az, az + dz];
  G05.fill(Math.min(...xs) - hw - 1, -1, Math.min(...zs) - hw - 1, Math.max(...xs) + hw + 1, B.arch + B.rail + 4, Math.max(...zs) + hw + 1, (x, y, z) => {
    const u = (x - ax) * ux + (z - az) * uz, v = -(x - ax) * uz + (z - az) * ux; if (u < 0 || u > L || Math.abs(v) > hw + 0.6) return false;
    const d = deck(u), av = Math.abs(v);
    if (av < hw - 1 && y < d && y > d - 1.6) return true;                                                     // (the planks)
    if (av > hw - 1 && av < hw && y < d + 0.5 && y > d - 3) return true;                                      // (the side beams)
    const post = (u % 14 < 1.6) || u > L - 1.6;
    if (av > hw - 1.6 && av < hw - 0.2 && post && y > d - 2 && y < d + B.rail + 0.6) return true;             // (posts)
    if (av > hw - 1.4 && av < hw - 0.4 && ((y > d + B.rail - 1.4 && y < d + B.rail) || (y > d + B.rail / 2 - 0.7 && y < d + B.rail / 2 + 0.4))) return true;   // (rails)
    if (av > hw - 1.4 && av < hw - 0.4 && u % 28 < 1.4 && y < d - 1.5 && y > -2.6) return true;              // (legs into the water)
    return false; }, (x, y, z, i, j, k) => { const u = (x - ax) * ux + (z - az) * uz, v = -(x - ax) * uz + (z - az) * ux, d = deck(u);
      if (Math.abs(v) < hw - 1 && y > d - 1.6) return Math.floor(u / 2.4) % 2 ? C.plank : (hash(Math.floor(u / 2.4), 0, 0, 93) < 0.5 ? C.plank2 : C.plank);
      return y > d + B.rail - 2.4 ? C.fence : C.fenceD; });
  // (stone pads where it lands)
  G05.fill(Math.min(...xs) - hw, -1, Math.min(...zs), Math.max(...xs) + hw, 0, Math.max(...zs), (x, y, z) => {
    const u = (x - ax) * ux + (z - az) * uz, v = -(x - ax) * uz + (z - az) * ux;
    return Math.abs(v) < hw && (u < 5 || u > L - 5); }, C.stone);
  // (lanterns on the four end posts)
  for (const u of [2, L - 2]) for (const s of [-1, 1]) { const x = ax + ux * u - uz * s * (hw - 2), z = az + uz * u + ux * s * (hw - 2), y = deck(u) + B.rail + 2;
    lanternAt(G05, x, y, z, lights, 0.5); }
}
// (a lantern standing or hung at x, y, z: a dark frame, warm glass; it lights what is near it)
function lanternAt(G05, x, y, z, lights, size = 1, k = 0.9) {
  const a = 2.6 * size, b = 3.4 * size;
  G05.box(x - a, y + b, z - a, x + a, y + b + 0.8, z + a, C.timberD); G05.box(x - a * 0.5, y + b + 0.8, z - a * 0.5, x + a * 0.5, y + b + 1.6, z + a * 0.5, C.timberD);
  G05.box(x - a, y - b - 0.8, z - a, x + a, y - b, z + a, C.timberD);
  G05.box(x - a + 0.4, y - b, z - a + 0.4, x + a - 0.4, y + b, z + a - 0.4, (xx, yy, zz) => (Math.abs(Math.abs(xx - x) - (a - 0.6)) < 0.3 && Math.abs(Math.abs(zz - z) - (a - 0.6)) < 0.3) ? C.timberD : C.lamp);
  lights.push({ p: [x, y, z], c: [1, 0.68, 0.32], r: 34 * size + 6, k, g: 20 * size + 5 });
}

// (the fence: all four sides, with the 1.8 m front and 1.2 m back openings -- posts every 16, two rails, a lantern
//  on every fourth post; the hill's stone edge below it)
function makeFence(G1, G05, W, lights) {
  const F = W.fence, m = W.metersPerUnit;
  // (allow 2.5 units for the widest post cap plus 0.5 for grid rounding, keeping both openings clear)
  // (at the back right the rock wall with the waterfall stands in the fence's place)
  const RW = W.rockWall;
  const runs = [[[F.x0, F.front], [-0.9 / m - 3, F.front]], [[0.9 / m + 3, F.front], [F.right, F.front]],
    // The north fence now lies behind the rock wall: continue to the east boundary, then join the rock's north side.
    // Keep every fence run on the same outer boundary used by floorAt; the house walls close the west and north-west.
    [[F.right, F.front], [F.right, RW.z1 + 2]], [[F.gate[1] + 3, F.back], [F.right, F.back]],
    [[F.right, F.back], [F.right, RW.z0 + 2]],
    [[F.x0, Math.max(...W.house.steps.map(s => s.z1)) + 2], [F.x0, F.front]]];   // (round 2: from the west wing's south tread)
  let n = 0;
  for (const [[x0, z0], [x1, z1]] of runs) {
    const L = Math.hypot(x1 - x0, z1 - z0), ux = (x1 - x0) / L, uz = (z1 - z0) / L, steps = Math.round(L / 16);
    for (let m = 0; m <= steps; m++) { const x = x0 + ux * L * m / steps, z = z0 + uz * L * m / steps, lamp = n++ % 4 === 0;
      if (pondQ(W, x, z) < 1.2) continue;
      G1.box(x - 1.5, -2, z - 1.5, x + 1.5, lamp ? 24 : 23, z + 1.5, C.fenceD); G1.box(x - 2, 23, z - 2, x + 2, 24, z + 2, C.fence);
      if (lamp) { G1.box(x - 2.5, 24, z - 2.5, x + 2.5, 25, z + 2.5, C.fenceD); lanternAt(G05, x, 29.5, z, lights, 0.85, 0.9); } }
    for (const y of [9, 18]) for (let t = 0; t < L; t += 0.5) { const x = x0 + ux * t, z = z0 + uz * t;
      G1.box(x - (uz ? 0.6 : 0.3), y, z - (ux ? 0.6 : 0.3), x + (uz ? 0.6 : 0.3), y + 2.2, z + (ux ? 0.6 : 0.3), hash(Math.floor(t / 16), y, 0, 95) < 0.5 ? C.fence : C.plank2); }
  }
}

// (flowers: hydrangeas in round heads over dark leaves along the fence and by the house, little flowers in the grass, pots)
function makeFlowers(G05, G1, W) {
  const C = SWAY_COLORS;
  // (keep existing flower positions, except where step 3 puts water, crossing stones or the viewing deck. Step 4: the row
  //  that stood across the lawn's south part -- along the old, smaller yard's fence -- now along the real south fence, and
  //  the ones by the old hall moved to the new house)
  W = { ...W, ground: { x0: -260, x1: 236, z0: -200, z1: 166 }, fence: { front: 150, right: 216, back: -186, x0: -252 }, pond: { x: 128, z: 66, rx: 56, rz: 42 } };
  const F = W.fence, H = WORLD.house, m = WORLD.metersPerUnit, Lv = H.living, Gy = H.gallery, FW = WORLD.fence;
  const clear = (x, z, pad) => inWater(WORLD, x, z) || pondQ(WORLD, x, z) < 1.3 || onDeck(WORLD, x, z, pad) || onStones(WORLD, x, z, pad) || onBridge(WORLD, x, z, pad) || inRockWall(WORLD, x, z, pad) ||
    inStream(x + pad, z) || inStream(x - pad, z) || inStream(x, z + pad) || inStream(x, z - pad) || inHouse(WORLD, x, z, pad);
  const hyd = (x, z, s = 1) => { if (clear(x, z, 10) || [-10, 0, 10].some(dx => [-10, 0, 10].some(dz => inWater(WORLD, x + dx, z + dz)))) return;
    const cs = pick(hash(Math.round(x), 0, Math.round(z), 96), [C.hyd1, C.hyd4], [C.hyd2, C.hyd4], [C.hyd3, C.hyd4], [C.hyd1, C.hyd2]);
    G1.fill(x - 7 * s, 0.4, z - 6 * s, x + 7 * s, 7 * s, z + 6 * s, (xx, y, zz) => ((xx - x) / (7 * s)) ** 2 + ((y - 1) / (6.5 * s)) ** 2 + ((zz - z) / (6 * s)) ** 2 < 1 && hash(Math.floor(xx), Math.floor(y), Math.floor(zz), 97) < 0.85, (xx, y, zz, i, j, k) => hash(i, j, k, 98) < 0.4 ? C.bush : C.bush2);
    for (let m = 0; m < 6; m++) { const a = hash(Math.round(x), m, Math.round(z), 99) * 6.283, d = (2 + 3.5 * hash(m, Math.round(x), 1, 99)) * s, hx = x + Math.cos(a) * d, hz = z + Math.sin(a) * d * 0.8, hy = 5 * s + 2.5 * hash(m, 2, Math.round(z), 99), r = (2.2 + hash(m, 3, 0, 99)) * s;
      G05.fill(hx - r, hy - r, hz - r, hx + r, hy + r, hz + r, (xx, y, zz) => Math.hypot(xx - hx, (y - hy) * 1.2, zz - hz) < r, (xx, y, zz, i, j, k) => hash(i, j, k, 100) < 0.7 ? cs[0] : cs[1]); } };
  for (let x = FW.x0 + 14; x < 13.3 / m; x += 22 + 14 * hash(Math.round(x), 0, 0, 101)) { if (Math.abs(x) < 1.4 / m || pondQ(WORLD, x, FW.front - 8) < 1.3) continue; if (hash(Math.round(x), 1, 0, 101) < 0.75) hyd(x, FW.front - 8, 0.8 + 0.25 * hash(Math.round(x), 2, 0, 101)); }
  for (let z = -170; z < F.front - 20; z += 24 + 12 * hash(0, Math.round(z), 0, 102)) { if (pondQ(W, F.right - 9, z) < 1.6 || Math.abs(z - W.fall.z) < 40) continue; if (hash(0, Math.round(z), 1, 102) < 0.6) hyd(F.right - 9, z, 0.85); }
  // (2026-11-07, the new house: by the terrace's east edge, along the west wing's south tread; round 2: moved with them)
  const u = (v) => v / m;
  for (const [x, z, s] of [[u(-4.95), u(-0.9), 1.0], [u(-4.95), u(3.0), 1.0], [u(-11.2), u(5.4), 1.0], [u(-9.3), u(5.4), 0.9], [u(-6.9), u(5.15), 0.85],
    // (2026-11-08: the two at the tree's foot moved with it, off the path to the back gate)
    [WORLD.tree.x + 34, WORLD.tree.z + 40, 0.9], [WORLD.tree.x - 4, WORLD.tree.z + 44, 0.8], [W.pond.x - 70, W.pond.z + 40, 1.0]]) hyd(x, z, s);
  // (little flowers in the grass, in loose groups -- thick near the edges and the house, few in the middle where they stand)
  for (let n = 0; n < 450; n++) { const x = W.ground.x0 + 10 + (W.ground.x1 - W.ground.x0 - 20) * hash(n, 0, 0, 103), z = W.ground.z0 + 10 + (W.ground.z1 - W.ground.z0 - 20) * hash(n, 1, 0, 103);
    if (Math.hypot(x, z) < 80 && hash(n, 2, 0, 103) < 0.85) continue; if (pondQ(W, x, z) < 1.15 || clear(x, z, 3) || onLink(WORLD, x, z, 2)) continue;
    if (fbm(x / 30, z / 30, 104) < 0.45) continue;
    const c = pick(hash(n, 3, 0, 103), C.flW, C.flY, C.flR, C.hyd1, C.flW, C.flO), h = 1.5 + 2 * hash(n, 4, 0, 103);
    G05.box(x - 0.25, 0.4, z - 0.25, x + 0.25, h, z + 0.25, C.vine); G05.box(x - 0.75, h, z - 0.75, x + 0.75, h + 1, z + 0.75, c); }
  // (pots of flowers: the terrace's outer corners. 2026-11-08: the one at the covered gallery's open east end gone -- that
  //  end is the way down to the stepping stones now, and one carried up its steps bumped it)
  const pots = [[u(-6.1), u(-1.85), H.low], [u(-6.1), u(4.3), H.low]];
  for (const [x, z, F0] of pots) {
    const C = POT_COLORS.get(F0 + 5);
    G1.box(x - 3, F0, z - 3, x + 3, F0 + 5, z + 3, C.pot);
    G05.fill(x - 4, F0 + 5, z - 4, x + 4, F0 + 11, z + 4, (xx, y, zz) => Math.hypot(xx - x, (y - F0 - 6) * 0.9, zz - z) < 4.2, (xx, y, zz, i, j, k) => hash(i, j, k, 105) < 0.35 ? pick(hash(i, j, k, 106), C.flR, C.flY, C.hyd3, C.flW) : C.bush2); }
  return { foot: pots.map(([x, z]) => [x - 3, z - 3, x + 3, z + 3]) };
}

// (in the house, for the look of it as in the pictures. 2026-11-07, user: "the open living room: the sofa, the long table
//  and the tea and coffee corner all in it, open to the lawn; the old furniture off the grass and in". The cream sofa with
//  lilac cushions on a rug, its back to the west gallery, looking out over the porch to the lawn, the low tea table before
//  it; the long table for eight south of them; the tea and coffee corner in the south-west corner. In the west gallery's
//  north end -- the reading corner -- the bookshelf, the photo's frame and a low cabinet. The three rooms left empty.
//  For looking at: the test furniture the people sit on and take books from is still the page's, on the lawn)
// (2026-11-14) The frames photos hang in: each one's plaster face, worked out by Grid.r's rule from the same numbers
// makeInterior draws it with (below: P, wz), so the page's picture (yard_photo.js) lies right on it, not a cell off.
// The id is what the saved photo names as its frame.
export function photoFrames(W) {
  const P = W.photoWall, wz = W.house.z0 + W.house.wall + 0.6;
  const cells = (a, b, o = 0) => [o + Math.ceil(a - o - 0.5), o + Math.ceil(b - o - 0.5)];
  const [x0, x1] = cells(P.center.x - P.w / 2, P.center.x + P.w / 2), [y0, y1] = cells(P.center.y - P.h / 2, P.center.y + P.h / 2, -0.6);
  return [{ id: 'common-1', name: '公共角的画框', x0, x1, y0, y1, z: cells(wz, wz + 1.4)[1], normal: P.normal.clone() }];
}
function makeInterior(G05, G1, W, lights, split) {
  const H = W.house, T = H.wall, Lv = H.living, F0 = H.floor, m = W.metersPerUnit, u = (v) => v / m, foot = [];
  // ---- the sofa: 2.3 m, its back to the west gallery's posts, facing east; a rug under it and the tea table
  const sx0 = u(-12.45), sc = u(0.7), sz0 = sc - 34, sz1 = sc + 34, sd = 26;
  G1.box(u(-12.3), F0, u(-0.4), u(-9.75), F0 + 1, u(1.8), (x, y, z, i, j, k) => (x < u(-12.1) || x > u(-9.95) || z < u(-0.2) || z > u(1.6)) ? C.rug2 : (((i + k) >> 2) % 3 === 0 ? C.rug2 : C.rug));
  split.begin();
  G1.box(sx0, F0, sz0, sx0 + sd, F0 + 7, sz1, C.cream2); G1.box(sx0 + 7, F0 + 7, sz0 + 5, sx0 + sd - 1, F0 + 12, sz1 - 5, C.cream);
  G1.box(sx0, F0 + 7, sz0, sx0 + 7, F0 + 29, sz1, C.cream2); G1.box(sx0 + 7, F0 + 12, sz0 + 6, sx0 + 10, F0 + 26, sz1 - 6, C.cream);
  for (const z of [sz0, sz1 - 5]) G1.box(sx0, F0 + 7, z, sx0 + sd, F0 + 18, z + 5, C.cream2);
  for (const z of [sz0 + 10, sc - 4, sz1 - 18]) G1.box(sx0 + 10, F0 + 12, z, sx0 + 13, F0 + 21, z + 8, C.pillow);
  split.end('sofa', '沙发', [sx0, sz0, sx0 + sd, sz1], F0, { seat: { facing: [1, 0], top: 12, count: 3 } });
  const tx = sx0 + sd + 18, tz = sc;
  split.begin();
  G1.box(tx - 9, F0 + 12, tz - 16, tx + 9, F0 + 14, tz + 16, C.fence); for (const [a, b] of [[-8, -15], [7, -15], [-8, 14], [7, 14]]) G1.box(tx + a, F0, tz + b, tx + a + 1, F0 + 12, tz + b + 1, C.fenceD);
  G05.box(tx - 2.5, F0 + 14, tz - 2.5, tx + 2.5, F0 + 18, tz + 2.5, C.china); G05.box(tx - 1, F0 + 18, tz - 1, tx + 1, F0 + 19, tz + 1, C.china); G05.box(tx + 2.5, F0 + 15.5, tz - 0.5, tx + 4.5, F0 + 16.5, tz + 0.5, C.china);
  for (const [a, b] of [[-5, 8], [4, 8], [-5, -8], [4, -9]]) { G05.box(tx + a - 1, F0 + 14, tz + b - 1, tx + a + 1, F0 + 15.5, tz + b + 1, C.china); G05.box(tx + a - 0.5, F0 + 15, tz + b - 0.5, tx + a + 0.5, F0 + 15.5, tz + b + 0.5, C.tea); }
  G05.box(tx - 6, F0 + 14, tz - 2, tx - 3, F0 + 15.5, tz + 2, C.flY);
  split.end('tea-table', '茶几', [tx - 9, tz - 16, tx + 9, tz + 16], F0);
  // ---- the long table: 2.0 x 0.9 m, its top 0.72 m up; three chairs each side and one at each end, all turned to it
  const dx = u(-10.2), dz = u(3.35), dw = 29.5, dd = 13.2, dt = F0 + 21;
  split.begin();
  G1.box(dx - dw, dt, dz - dd, dx + dw, dt + 1.5, dz + dd, (x, y, z) => (Math.abs(x - dx) > dw - 1 || Math.abs(z - dz) > dd - 1) ? C.timberD : C.plank);
  for (const [a, b] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) G1.box(dx + a * (dw - 2.5) - 1, F0, dz + b * (dd - 2.5) - 1, dx + a * (dw - 2.5) + 1, dt, dz + b * (dd - 2.5) + 1, C.timberD);
  G05.box(dx - 1.5, dt + 1.5, dz - 1.5, dx + 1.5, dt + 6, dz + 1.5, C.umbB);   // (a vase of flowers in the middle, plates round it)
  G05.fill(dx - 4, dt + 6, dz - 4, dx + 4, dt + 11, dz + 4, (x, y, z) => Math.hypot(x - dx, (y - dt - 8) * 1.1, z - dz) < 3.6, (x, y, z, i, j, k) => pick(hash(i, j, k, 110), C.flW, C.blos, C.hyd1, C.bush2));
  split.end('dining-table', '长桌', [dx - dw, dz - dd, dx + dw, dz + dd], F0);
  let chairIndex = 0;
  const chair = (x, z, fx, fz) => {   // (fx, fz: which way it faces -- toward the table)
    split.begin();
    G1.box(x - 5, F0 + 11.5, z - 5, x + 5, F0 + 12.5, z + 5, C.plank2);
    for (const [a, b] of [[-4, -4], [3, -4], [-4, 3], [3, 3]]) G1.box(x + a, F0, z + b, x + a + 1, F0 + 11.5, z + b + 1, C.timberD);
    const bxx = x - fx * 4.5, bzz = z - fz * 4.5;
    G1.box(bxx - (fz ? 5 : 0.6), F0 + 12.5, bzz - (fx ? 5 : 0.6), bxx + (fz ? 5 : 0.6), F0 + 26, bzz + (fx ? 5 : 0.6), (xx, y) => y > F0 + 23 || y < F0 + 14 ? C.timber : C.cream);
    split.end('dining-chair-' + ++chairIndex, '餐椅 ' + chairIndex, [x - 5, z - 5, x + 5, z + 5], F0, { seat: { facing: [fx, fz], top: 12.5 } }); };
  for (const a of [-20, 0, 20]) { chair(dx + a, dz - dd - 5.5, 0, 1); chair(dx + a, dz + dd + 5.5, 0, -1); }
  chair(dx - dw - 5.5, dz, 1, 0); chair(dx + dw + 5.5, dz, -1, 0);
  // ---- the tea and coffee corner: a counter in the south-west corner, cupboard doors below; on it the coffee machine,
  //  the kettle, cups, jars of tea; a lantern hung over it
  const cx0 = u(-12.55), cx1 = u(-12.0), cz0 = u(3.0), cz1 = u(4.4), ct = F0 + 26;
  split.begin();
  G1.box(cx0, F0, cz0, cx1, ct, cz1, (x, y, z, i, j, k) => y > ct - 1.5 ? C.plankD : (x > cx1 - 1 && (Math.abs(z - (cz0 + cz1) / 2) < 0.6 || ((z - cz0) % 16) < 0.8 || y < F0 + 2)) ? C.timberD : (x > cx1 - 1 ? C.plank : C.timber));
  const cm = (cx0 + cx1) / 2;
  G05.box(cm - 4, ct, cz0 + 3, cm + 3, ct + 12, cz0 + 11, (x, y) => y > ct + 10 || y < ct + 2 ? C.iron : C.china); G05.box(cm + 3, ct + 4, cz0 + 6, cm + 5, ct + 5, cz0 + 8, C.iron);   // (the coffee machine)
  G05.box(cm - 2.5, ct, cz0 + 17, cm + 2.5, ct + 6, cz0 + 22, C.tea); G05.box(cm - 1, ct + 6, cz0 + 19, cm + 1, ct + 7, cz0 + 20, C.timberD);   // (the kettle)
  for (let q = 0; q < 4; q++) G05.box(cm - 1 + (q % 2) * 3, ct, cz0 + 27 + (q >> 1) * 3, cm + 0.5 + (q % 2) * 3, ct + 2, cz0 + 28.5 + (q >> 1) * 3, C.china);
  for (let q = 0; q < 4; q++) G05.box(cm - 4, ct, cz0 + 36 + q * 4, cm - 1, ct + 4 + (q % 2), cz0 + 39 + q * 4, pick(q / 4, C.bk4, C.bk3, C.tea, C.bk1));
  split.end('coffee-counter', '茶水柜', [cx0, cz0, cx1, cz1], F0);
  // (a standing lantern by the sofa's south end, plants in pots by two of the living room's posts)
  split.begin();
  const lx = u(-12.25), lz = u(2.15); G1.box(lx - 0.5, F0, lz - 0.5, lx + 0.5, F0 + 26, lz + 0.5, C.iron); lanternAt(G05, lx, F0 + 30, lz, lights, 0.8, 1.0);
  split.end('floor-lantern', '落地灯', [lx - 2.6, lz - 2.6, lx + 2.6, lz + 2.6], F0);
  let potIndex = 0;
  for (const [px, pz] of [[u(-8.85), u(-1.75)], [u(-8.85), u(4.4)]]) {
    split.begin(); G1.box(px - 3, F0, pz - 3, px + 3, F0 + 5, pz + 3, C.pot);
    G05.fill(px - 4.5, F0 + 5, pz - 4.5, px + 4.5, F0 + 16, pz + 4.5, (x, y, z) => Math.hypot(x - px, (y - F0 - 9) * 0.7, z - pz) < 4.6, (x, y, z, i, j, k) => hash(i, j, k, 109) < 0.15 ? C.leaf2 : C.bush);
    split.end('plant-pot-' + ++potIndex, '盆栽 ' + potIndex, [px - 4.6, pz - 4.6, px + 4.6, pz + 4.6], F0); }
  // (round 2: on the terrace, under the wisteria, two armchairs looking out over the lawn and a little table between
  //  them -- what one sees from the lawn and wants to go and sit in)
  let armchairIndex = 0;
  const armchair = (x, z) => { const y = H.low;
    split.begin();
    G1.box(x - 10, y, z - 11, x + 10, y + 9, z + 11, (xx, yy) => yy < y + 2 ? C.timberD : C.timber);
    G1.box(x - 9, y + 9, z - 9, x + 10, y + 12, z + 9, C.cream);
    G1.box(x - 10, y + 9, z - 11, x - 6, y + 27, z + 11, C.timber); G1.box(x - 6, y + 12, z - 9, x - 3, y + 25, z + 9, C.cream);
    for (const s of [-1, 1]) G1.box(x - 10, y + 9, s < 0 ? z - 11 : z + 9, x + 10, y + 17, s < 0 ? z - 9 : z + 11, C.timberD);
    G1.box(x - 3, y + 12, z - 4, x, y + 19, z + 4, C.pillow);
    split.end('armchair-' + ++armchairIndex, '露台扶手椅 ' + armchairIndex, [x - 10, z - 11, x + 10, z + 11], y, { seat: { facing: [1, 0], top: 12 } }); };
  armchair(u(-6.5), u(0.0)); armchair(u(-6.5), u(2.4));
  { const x = u(-6.5), z = u(1.2), y = H.low;
    split.begin();
    G1.box(x - 5, y + 14, z - 5, x + 5, y + 15.5, z + 5, C.plankD); G1.box(x - 1, y, z - 1, x + 1, y + 14, z + 1, C.timberD); G1.box(x - 4, y, z - 4, x + 4, y + 1, z + 4, C.timberD);
    G05.box(x - 1.5, y + 15.5, z + 1, x + 0.5, y + 17.5, z + 3, C.china); G05.box(x - 1, y + 17, z + 1.5, x, y + 17.5, z + 2.5, C.tea);
    G05.box(x + 0.5, y + 15.5, z - 3, x + 2.5, y + 19, z - 1, C.umbB); G05.fill(x - 1, y + 19, z - 4.5, x + 4, y + 23, z + 0.5, (xx, yy, zz) => Math.hypot(xx - x - 1.5, yy - y - 20.5, zz - z + 2) < 2.4, (xx, yy, zz, i, j, k) => pick(hash(i, j, k, 111), C.wist, C.flW, C.wist2, C.bush2));
    split.end('terrace-table', '露台小桌', [x - 5, z - 5, x + 5, z + 5], y); }

  // ---- the reading corner, at the west gallery's north end: the bookshelf on its west wall, facing east -- 1.36 m wide,
  //  1.57 m tall, books of many colours, a few gaps; the photo's frame on the north wall, a low cabinet under it
  const bx0 = H.x0 + T + 0.6, bx1 = bx0 + 8, bz0 = u(-6.95), bz1 = bz0 + 40;
  split.begin();
  G1.box(bx0, F0, bz0, bx1, F0 + 46, bz1, (x, y, z) => (z < bz0 + 1.5 || z > bz1 - 1.5 || y > F0 + 44.4 || x < bx0 + 1) ? C.timber : 0);
  const shelves = [0, 11, 22, 33].map(y => F0 + y); for (const y of shelves) G1.box(bx0, y, bz0, bx1, y + 1.4, bz1, C.timber);
  const shelf = split.end('bookshelf', '书架', [bx0, bz0, bx1, bz1], F0, { slots: [], slotWidths: [] });
  let bookIndex = 0;
  for (const y of shelves) { let z = bz0 + 1.5; while (z < bz1 - 3) { const w = 1 + Math.floor(hash(Math.round(z * 2), Math.round(y), 0, 107) * 2) * 0.5 + 0.5, h = 6 + 3 * hash(Math.round(z * 2), Math.round(y), 1, 107);
      if (hash(Math.round(z * 2), Math.round(y), 2, 107) < 0.08) { z += 3; continue; }
      split.begin();
      G05.box(bx0 + 1.5, y + 1.4, z, bx1 - 0.5, y + 1.4 + h, z + w, pick(hash(Math.round(z * 2), Math.round(y), 3, 107), C.bk1, C.bk2, C.bk3, C.bk4, C.bk5, C.cream2));
      const slot = [(bx0 + bx1 + 1) / 2, y + 1.4, z + w / 2]; shelf.slots.push(slot);
      shelf.slotWidths.push(w);
      split.end('book-' + ++bookIndex, '书 ' + bookIndex, [bx0 + 1.5, z, bx1 - 0.5, z + w], y + 1.4, { book: true, slot: bookIndex - 1 });
      z += w + 0.5; } }
  const P = W.photoWall, wz = H.z0 + T + 0.6;
  G1.box(P.center.x - P.w / 2 - 1.5, P.center.y - P.h / 2 - 1.5, wz - 0.4, P.center.x + P.w / 2 + 1.5, P.center.y + P.h / 2 + 1.5, wz + 1.2, C.timberD);
  G1.box(P.center.x - P.w / 2, P.center.y - P.h / 2, wz, P.center.x + P.w / 2, P.center.y + P.h / 2, wz + 1.4, C.plaster);
  const kx0 = P.center.x - 16, kx1 = P.center.x + 16, km = (kx0 + kx1) / 2, kt = F0 + 21;
  split.begin();
  G1.box(kx0, F0, wz, kx1, kt, wz + 10, (x, y) => (y > kt - 2 || Math.abs(x - km) < 0.6 || x < kx0 + 1 || x > kx1 - 1) ? C.timber : (Math.abs(y - F0 - 10) < 0.6 ? C.timberD : C.plank));
  G05.box(kx1 - 8, kt, wz + 3, kx1 - 5, kt + 5, wz + 6, C.umbB);
  G05.fill(kx1 - 10, kt + 5, wz + 1, kx1 - 3, kt + 10, wz + 8, (x, y, z) => Math.hypot(x - kx1 + 6.5, y - kt - 7, z - wz - 4.5) < 3.2, (x, y, z, i, j, k) => pick(hash(i, j, k, 108), C.flR, C.flW, C.hyd3, C.bush2));
  split.end('reading-cabinet', '阅读角矮柜', [kx0, wz, kx1, wz + 10], F0);
  // (a round rug in the corner, and a low stool to sit and read on)
  G1.fill(u(-14.6), F0, u(-6.6), u(-13.0), F0 + 1, u(-4.6), (x, y, z) => Math.hypot(x - u(-13.8), z - u(-5.6)) < u(0.8), (x, y, z, i, j, k) => Math.hypot(x - u(-13.8), z - u(-5.6)) > u(0.62) ? C.rug : C.rug2);
  split.begin();
  G1.box(u(-13.65), F0 + 1, u(-5.75), u(-13.35), F0 + 13, u(-5.45), (x, y) => y > F0 + 11 ? C.pillow : C.timber);
  split.end('reading-stool', '阅读凳', [u(-13.65), u(-5.75), u(-13.35), u(-5.45)], F0, { seat: { facing: [1, 0], top: 13 } });
  return { foot };
}

// ======== lighting it once, and making the mesh ========
const DIRS = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]];
const CORNERS = [[[1, 0, 1], [1, 0, 0], [1, 1, 0], [1, 1, 1]], [[0, 0, 0], [0, 0, 1], [0, 1, 1], [0, 1, 0]], [[0, 1, 1], [1, 1, 1], [1, 1, 0], [0, 1, 0]],
                 [[0, 0, 0], [1, 0, 0], [1, 0, 1], [0, 0, 1]], [[0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], [[1, 0, 0], [0, 0, 0], [0, 1, 0], [1, 1, 0]]];
// (what blocks the light: one coarse map, 2 units a cell, of everything that casts)
class Occ {
  constructor(b) { this.b = b; this.nx = (b.x1 - b.x0) / 2; this.ny = (b.y1 - b.y0) / 2; this.nz = (b.z1 - b.z0) / 2; this.a = new Uint8Array(this.nx * this.ny * this.nz); }
  idx(x, y, z) { const i = Math.floor((x - this.b.x0) / 2), j = Math.floor((y - this.b.y0) / 2), k = Math.floor((z - this.b.z0) / 2);
    return (i < 0 || j < 0 || k < 0 || i >= this.nx || j >= this.ny || k >= this.nz) ? -1 : (i * this.ny + j) * this.nz + k; }
  // (second part: leaves are marked 2 -- they shade other leaves, so the crown keeps its billows, but nothing else: in the
  //  picture the parasol and the loungers under it are in the gold, not in the crown's shade)
  *mark(G, matrix) { const s = G.s, point = new THREE.Vector3(); let count = 0; for (const [i, j, k, c] of G.cells()) { if (++count % 256 === 0) yield; const P = PAL[c]; if (!P.cast && !P.leaf) continue; if (P.dapple && hash(i, j, k, 60) > P.dapple) continue; const v = P.leaf ? 2 : 1;
    if (s < 2) { point.set((i + 0.5) * s, G.oy + (j + 0.5) * s, (k + 0.5) * s); if (matrix) point.applyMatrix4(matrix);
      const n = this.idx(point.x, point.y, point.z); if (n >= 0 && (!this.a[n] || v === 1)) this.a[n] = v; continue; }
    for (let a = 0; a < s; a += 2) for (let b = 0; b < s; b += 2) for (let d = 0; d < s; d += 2) {
      point.set(i * s + a + 1, G.oy + j * s + b + 1, k * s + d + 1); if (matrix) point.applyMatrix4(matrix);
      const n = this.idx(point.x, point.y, point.z); if (n >= 0 && (!this.a[n] || v === 1)) this.a[n] = v; } } }
  // (2026-11-07: the highest thing that casts over each column -- see covered)
  *finish() { const { nx, ny, nz, a } = this; this.top = new Int16Array(nx * nz).fill(-1);
    for (let i = 0; i < nx; i++) { for (let j = 0; j < ny; j++) for (let k = 0; k < nz; k++) if (a[(i * ny + j) * nz + k] === 1) this.top[i * nz + k] = j; yield; } }
  // (something that casts stands over this point: a sky ray that ends here unblocked, but under a roof, has not seen the
  //  sky. Its 70 units fell short of the walls and roof in a 3 m room, and the rooms' walls were lit in steps as if open)
  covered(x, y, z) { const i = Math.floor((x - this.b.x0) / 2), k = Math.floor((z - this.b.z0) / 2);
    if (i < 0 || k < 0 || i >= this.nx || k >= this.nz) return false; return this.top[i * this.nz + k] > Math.floor((y - this.b.y0) / 2); }
  // (how far along a way out of here before something is in it; Infinity if nothing. leaf: leaves count)
  ray(x, y, z, dx, dy, dz, maxL, step = 2, leaf = false) { for (let t = step; t < maxL; t += step) { const n = this.idx(x + dx * t, y + dy * t, z + dz * t); if (n < 0) { if (y + dy * t > this.b.y1 || y + dy * t < this.b.y0) return Infinity; continue; } const v = this.a[n]; if (v === 1 || (v === 2 && leaf)) return t; } return Infinity; }
}
const SKY_DIRS = [[0, 1, 0], [0.6, 0.8, 0], [-0.6, 0.8, 0], [0, 0.8, 0.6], [0, 0.8, -0.6]];
function* meshGrid(G, occ, lights, L, opt = {}) {
  const s = G.s, pos = [], idx = [], sway = [], normals = [], albedo = [], rooms = [];
  const timeNames = opt.times === true ? ['dusk', 'noon', 'night'] : opt.times ? [opt.times] : [];
  const times = timeNames.length ? timeNames.map(t => WORLD_TIMES[t]) :
    [{ dir: L, amb: opt.amb || [0.44, 0.35, 0.47], sun: opt.sun || [2.0, 1.36, 0.58] }];
  const colors = times.map(() => []);
  const point = new THREE.Vector3(), normal = new THREE.Vector3();
  const AO = [0.5, 0.68, 0.84, 1];
  const lb = lights.filter(l => l.r);   // (glow-only entries -- the small bulbs -- light nothing)
  // (the light on one face of one block -- kept, as the faces standing one above another are compared before joining)
  const lightCache = new Map();
  const exposed = (i, j, k, f) => { const [nx, ny, nz] = DIRS[f]; if (G.get(i + nx, j + ny, k + nz)) return false;
    return !(opt.cull && opt.cull((i + 0.5 + nx * 0.5) * s, G.oy + (j + 0.5 + ny * 0.5) * s, (k + 0.5 + nz * 0.5) * s, nx, ny, nz)); };
  const faceLight = (i, j, k, f, P) => {
    const key = ((((i + 2048) * 4096 + (j + 2048)) * 4096 + (k + 2048)) * 6) + f; let v = lightCache.get(key); if (v) return v;
    let [nx, ny, nz] = DIRS[f], x = (i + 0.5 + nx * 0.5) * s, y = G.oy + (j + 0.5 + ny * 0.5) * s, z = (k + 0.5 + nz * 0.5) * s;
    if (opt.matrix) { point.set(x, y, z).applyMatrix4(opt.matrix); normal.set(nx, ny, nz).transformDirection(opt.matrix);
      ({ x, y, z } = point); [nx, ny, nz] = normal.toArray(); }
    if (P.glow) v = times.flatMap(() => [P.glow, P.glow, P.glow]);
    else {
      // (sky: open above, and the faces turned up more so; sun: if it faces it and nothing is in the way)
      let sky = 1;
      if (occ && !opt.simple) { let open = 0; const o = 1.2;
        for (const [dx, dy, dz] of SKY_DIRS) { if (dx * nx + dy * ny + dz * nz < -0.2) continue; const sx = x + nx * o, sy = y + ny * o, sz = z + nz * o;
          open += occ.ray(sx, sy, sz, dx, dy, dz, 70, 2, !!P.leaf) === Infinity && !occ.covered(sx + dx * 70, sy + dy * 70, sz + dz * 70) ? 1 : 0.1; }
        sky = open / SKY_DIRS.length; }
      const up = 0.72 + 0.28 * ny - (ny < 0 ? 0.15 : 0);
      const a = (0.3 + 0.7 * sky) * up;
      // (2026-11-07, light: under a roof the evening is the lamps' -- a little warm in the air, and the lanterns count for more)
      const insideDay = occ && !opt.simple && occ.covered(x, y + 1, z) ? 1 : 0;
      let insideNight = insideDay;
      // At night, thin pergola slats must not switch the room's warm fill on/off in hard squares.
      if (times.some(T => !T.sun.some(c => c > 0)) && occ && !opt.simple) {
        insideNight = 0;
        for (const dx of [-10, -5, 0, 5, 10]) for (const dz of [-10, -5, 0, 5, 10]) insideNight += occ.covered(x + dx, y + 1, z + dz) ? 1 / 25 : 0;
      }
      // Sky/roof visibility is shared by all fixed times; each sun direction is traced once.
      let lampR = 0, lampG = 0, lampB = 0;
      for (const l of lb) {
        const dx = l.p[0] - x, dy = l.p[1] - y, dz = l.p[2] - z, d2 = dx * dx + dy * dy + dz * dz;
        if (d2 > l.r * l.r) continue;
        const d = Math.sqrt(d2) || 1, fall = (1 - d / l.r) ** 2, facing = Math.max(0.25, (dx * nx + dy * ny + dz * nz) / d), k = l.k * fall * facing;
        lampR += l.c[0] * k; lampG += l.c[1] * k; lampB += l.c[2] * k;
      }
      v = [];
      for (const T of times) {
        const amb = T.amb, sunC = T.sun, L = T.dir, hasSun = sunC.some(c => c > 0);
        const inside = hasSun ? insideDay : insideNight;
        const ndl = nx * L.x + ny * L.y + nz * L.z;
        let sun = 0; const nd2 = P.leaf ? ndl * 0.55 + 0.45 : ndl;
        if (nd2 > 0 && hasSun) { sun = nd2; if (occ && !opt.simple && occ.ray(x + nx * 1.2, y + ny * 1.2, z + nz * 1.2, L.x, L.y, L.z, 320, 2, !!P.leaf) !== Infinity) sun = 0; }
        const lk = 1.15 + 1.05 * inside;
        let lr = amb[0] * a + sunC[0] * sun, lg = amb[1] * a + sunC[1] * sun, lb2 = amb[2] * a + sunC[2] * sun;
        if (inside) { lr = lr * (1 - 0.1 * inside) + 0.2 * inside; lg = lg * (1 - 0.12 * inside) + 0.1 * inside; lb2 = lb2 * (1 - 0.28 * inside); }
        // (the lanterns' warm light, stronger where it is dark)
        const boost = lk * (1.2 - 0.6 * Math.min(1, sun + sky * 0.5));
        lr += lampR * boost; lg += lampG * boost; lb2 += lampB * boost;
        if (opt.haze) { const t = Math.min(1, Math.max(0, (opt.haze.d0 - z) / opt.haze.len)) * opt.haze.k, Pc = P; lr = lr * (1 - t) + opt.haze.c[0] * t / Math.max(Pc.r, 0.05); lg = lg * (1 - t) + opt.haze.c[1] * t / Math.max(Pc.g, 0.05); lb2 = lb2 * (1 - t) + opt.haze.c[2] * t / Math.max(Pc.b, 0.05); }
        v.push(lr, lg, lb2);
      }
    }
    lightCache.set(key, v); return v;
  };
  const near = (u, w) => u.every((c, i) => Math.abs(c - w[i]) < 0.05);
  // (2026-11-07, user: "the posts break off halfway, the walls have holes and cracks from inside". A face skipped itself
  //  when the one under it was lit alike, but the run from below only went on while each face matched the run's FIRST
  //  one -- where the light changed slowly up a wall the two disagreed and a face was left out. Now each column of
  //  faces is split into runs once, from its foot up, and every face asks that: the top of its run, or null if inside one.
  //  Negative grid heights are real faces too: the slope and the balcony struts extend below the lawn.)
  const runs = new Map(), rk = (i, j, k, f) => (((i + 2048) * 4096 + (j + 2048)) * 4096 + (k + 2048)) * 6 + f;
  const runTop = (i, j, k, f, c, P) => {
    let v = runs.get(rk(i, j, k, f)); if (v !== undefined) { runs.delete(rk(i, j, k, f)); return v; }
    const same = (jj) => G.get(i, jj, k) === c && exposed(i, jj, k, f);
    // (the whole column at once, so it is split once; each face takes its answer out when its turn comes)
    let b = j; while (same(b - 1)) b--;
    for (let s = b; same(s);) { const Ls = faceLight(i, s, k, f, P); let t = s; while (same(t + 1) && near(faceLight(i, t + 1, k, f, P), Ls)) t++;
      for (let q = s; q <= t; q++) { const a = q === s ? t : null; if (q === j) v = a; else runs.set(rk(i, q, k, f), a); }
      s = t + 1; }
    return v; };
  const aoAt = (i, j, k, f, cn, P) => { if (P.glow) return 3; const [nx, ny, nz] = DIRS[f], ax = f < 2 ? [1, 2] : f < 4 ? [0, 2] : [0, 1];
    const o1 = [nx, ny, nz], o2 = [nx, ny, nz], o3 = [nx, ny, nz]; const sa = cn[ax[0]] ? 1 : -1, sb = cn[ax[1]] ? 1 : -1;
    o1[ax[0]] += sa; o2[ax[1]] += sb; o3[ax[0]] += sa; o3[ax[1]] += sb;
    const s1 = G.get(i + o1[0], j + o1[1], k + o1[2]) ? 1 : 0, s2 = G.get(i + o2[0], j + o2[1], k + o2[2]) ? 1 : 0, s3 = G.get(i + o3[0], j + o3[1], k + o3[2]) ? 1 : 0;
    return s1 && s2 ? 0 : 3 - s1 - s2 - s3; };
  let count = 0;
  for (const [i, j, k, c] of G.cells()) {
    if (++count % 64 === 0) yield;
    const P = PAL[c];
    for (let f = 0; f < 6; f++) {
      if (!exposed(i, j, k, f)) continue;
      const L0 = faceLight(i, j, k, f, P);
      // (2026-11-06, round 2 -- the yard cost 1.2 ms a frame at 1.3 million triangles: faces standing one above another, the
      //  same colour and lit alike, are drawn as one tall face -- walls, the trunk, grass, the hill's sides)
      let top = j;
      if (f !== 2 && f !== 3) { top = runTop(i, j, k, f, c, P); if (top === null) continue; }   // (inside a run that starts below)
      // (its colour: the block's own, a little different from its neighbours)
      const h = hash(i, j, k, 61), jv = 1 + (h - 0.5) * 2 * P.jit, jt = (hash(i, j, k, 62) - 0.5) * P.jit * 0.6;
      const r = P.r * jv * (1 + jt), g = P.g * jv, b = P.b * jv * (1 - jt);
      // (four corners, each darkened by the blocks round it -- the top ones by those round the top block)
      const base = pos.length / 3, aos = [];
      for (const cn of CORNERS[f]) {
        const jj = cn[1] ? top : j;
        pos.push((i + cn[0]) * s, G.oy + (jj + cn[1]) * s, (k + cn[2]) * s);
        const bend = P.sway ? Math.max(0, Math.min(1, (G.oy + (jj + cn[1]) * s - P.sway.base) / P.sway.rise)) : 0;
        sway.push(0.8 * bend * bend);
        const ao = aoAt(i, jj, k, f, cn, P); aos.push(ao); const m = AO[ao];
        for (let t = 0; t < times.length; t++) colors[t].push(Math.min(1, r * L0[t * 3] * m), Math.min(1, g * L0[t * 3 + 1] * m), Math.min(1, b * L0[t * 3 + 2] * m));
        if (opt.times) { normals.push(...DIRS[f]); albedo.push(...(P.glow ? [0, 0, 0] : [r * m, g * m, b * m])); }
        if (opt.rooms) rooms.push(P.room || 0);
      }
      if (aos[0] + aos[2] >= aos[1] + aos[3]) idx.push(base, base + 1, base + 2, base, base + 2, base + 3); else idx.push(base + 1, base + 2, base + 3, base + 1, base + 3, base);
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  geo.setAttribute('color', new THREE.Float32BufferAttribute(colors[0], 3));
  if (opt.times) {
    geo.userData.timeColors = Object.fromEntries(timeNames.map((time, i) => [time, i ? new THREE.Float32BufferAttribute(colors[i], 3) : geo.attributes.color]));
    // Dispose every uploaded time buffer, without visiting unused attributes each frame.
    geo.addEventListener('dispose', () => {
      for (const [time, attribute] of Object.entries(geo.userData.timeColors)) geo.setAttribute('yard_' + time, attribute);
      for (const [name, attribute] of Object.entries(geo.userData.lampSurface)) geo.setAttribute(name, attribute);
    });
    geo.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));
    geo.setAttribute('yardAlbedo', new THREE.Float32BufferAttribute(albedo, 3));
    // (2026-11-08: which room's inner face a vertex belongs to, 0 for everything else -- see paintLinens)
    if (opt.rooms) geo.setAttribute('yardRoom', new THREE.Float32BufferAttribute(rooms, 1));
    geo.userData.lampSurface = { normal: geo.attributes.normal, yardAlbedo: geo.attributes.yardAlbedo };
  }
  geo.setAttribute('sway', new THREE.Float32BufferAttribute(sway, 1));
  geo.setIndex(pos.length / 3 > 65535 ? new THREE.Uint32BufferAttribute(idx, 1) : new THREE.Uint16BufferAttribute(idx, 1));
  geo.computeBoundingSphere();
  geo.boundingSphere.radius += 1; // Include the maximum wind displacement in frustum culling.
  return geo;
}

// ======== far away: mountains standing out of a sea of cloud, the sky, the sun ========
function* makeFar(scene, W, time = 'dusk', cached) {
  const g = new THREE.Group(); g.name = 'yard:far';
  const T = WORLD_TIMES[time], L = T.dir, G = new Grid(16, -320), Gc = new Grid(40, -250);
  const farOpt = time === 'dusk' ? {} : { amb: T.amb, sun: T.sun };
  // (tall stone peaks, steep, trees on their tops -- far ones paler in the haze)
  const peaks = [[-700, -900, 70, 520], [-420, -1150, 90, 640], [-120, -1300, 80, 560], [180, -1100, 70, 600], [420, -1350, 100, 700], [700, -1000, 80, 520], [980, -1250, 90, 620],
    [-1000, -700, 90, 480], [1150, -650, 80, 460], [-300, -800, 50, 380], [560, -720, 55, 400], [880, -480, 60, 330], [-780, -420, 60, 300], [260, -1700, 120, 820], [-640, -1600, 120, 760],
    [1300, -1500, 130, 760], [40, -900, 40, 330],
    [-250, -300, 42, 600], [170, -330, 38, 560], [-430, -240, 36, 500]];   // (second part: nearer crags, green with trees, as behind the yard in the picture)
  if (!cached) {
  for (const pk of peaks) { pk[0] *= 1.35; pk[1] = pk[1] * 1.35 - 150; pk[3] *= 0.42; }
  for (const [px, pz, pr, ph] of peaks) G.fill(px - pr * 1.6, -320, pz - pr * 1.6, px + pr * 1.6, ph, pz + pr * 1.6, (x, y, z) => {
    const t = (y + 320) / (ph + 320), a = Math.atan2(z - pz, x - px), rr = pr * (1.25 - 0.55 * t) * (0.8 + 0.35 * noise2(a * 2.5 + px, y / 60, 70)); return Math.hypot(x - px, z - pz) < rr; },
    (x, y, z, i, j, k) => { const h = hash(i, j, k, 71); return h < 0.22 ? (h < 0.1 ? C.pine : C.moss) : (j % 4 === 0 ? C.rockF2 : (h < 0.6 ? C.rockF : C.stone2)); });
  // (trees on the peaks' tops)
  const tops = []; G.each((i, j, k) => { if (!G.get(i, j + 1, k) && hash(i, j, k, 72) < 0.7) tops.push([i, j, k]); });
  for (const [i, j, k] of tops) { const n = 1 + Math.floor(hash(i, j, k, 73) * 3); for (let t = 1; t <= n; t++) G.set(i, j + t, k, hash(i, j + t, k, 74) < 0.5 ? C.pine : C.pine2); }
  // (the sea of cloud below the hill, in puffs)
  Gc.fill(-1800, -250, -2000, 1800, -150, 400, (x, y, z) => { const n = fbm(x / 260, z / 260, 75); return y < -250 + 20 + 80 * Math.max(0, n - 0.35) * (Math.abs(z + 200) > 100 || Math.abs(x) > 300 ? 1 : 0.6); },
    (x, y, z, i, j, k) => hash(i, j, k, 76) < 0.5 ? C.cloud : C.cloud2);
  }
  let cachedIndex = 0;
  const haze = { c: [0.8, 0.56, 0.66], d0: -500, len: 2200, k: 0.45 };   // (round 2: was pale white-pink and read as near -- now lilac, less of it)
  for (const [GG, o] of [[G, { simple: true, haze, amb: [0.62, 0.52, 0.66], sun: [1.15, 0.8, 0.5] }], [Gc, { simple: true, haze: { ...haze, k: 0.35 }, amb: [0.95, 0.78, 0.85], sun: [0.55, 0.38, 0.28] }]]) {
    if (time !== 'dusk') o.haze = { ...o.haze, c: new THREE.Color(T.fog).toArray() };
    const geo = cached ? readGeometry(cached[cachedIndex++]) : yield* meshGrid(GG, null, [], L, { ...o, ...farOpt }); const m = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ vertexColors: true, fog: true, transparent: true })); m.renderOrder = -7; m.matrixAutoUpdate = false; g.add(m); }
  // (the sky: a gradient round the whole view -- warm and bright low toward the sun, pink round the horizon, lilac above)
  const sky = new THREE.SphereGeometry(2450, 48, 24), sp = sky.attributes.position, sc = [];
  const sunDir = time === 'dusk' ? new THREE.Vector3(0.4, 0.085, -0.91).normalize() : L;
  const [cA, cB, cC, cD, cE] = T.sky.map(c => new THREE.Color(c)), v = new THREE.Vector3(), cc = new THREE.Color();
  for (let n = 0; n < sp.count; n++) { v.fromBufferAttribute(sp, n).normalize(); const e = Math.max(0, v.y), toward = Math.max(0, v.dot(sunDir));
    cc.copy(cB).lerp(cC, Math.min(1, e * 2.2)).lerp(cD, Math.max(0, Math.min(1, (e - 0.4) * 1.6))); cc.lerp(cA, toward ** 2 * (1 - e) ** 3 * 0.35); cc.lerp(cA, toward ** 6 * (1 - e) * 0.95);
    if (v.y < 0) cc.lerp(cE, Math.min(1, -v.y * 4)); sc.push(cc.r, cc.g, cc.b); }
  sky.setAttribute('color', new THREE.Float32BufferAttribute(sc, 3));
  const skyM = new THREE.Mesh(sky, new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.BackSide, fog: false, depthWrite: false, transparent: true })); skyM.renderOrder = -10; g.add(skyM);
  // (the sun, low over the peaks on the right, with a glow round it)
  const cv = typeof document === 'undefined' ? new OffscreenCanvas(256, 256) : document.createElement('canvas'); cv.width = cv.height = 256; const x2 = cv.getContext('2d'), gr = x2.createRadialGradient(128, 128, 0, 128, 128, 128);
  gr.addColorStop(0, 'rgba(255,250,230,1)'); gr.addColorStop(0.12, 'rgba(255,240,200,1)'); gr.addColorStop(0.2, 'rgba(255,200,140,0.55)'); gr.addColorStop(0.5, 'rgba(255,170,120,0.18)'); gr.addColorStop(1, 'rgba(255,160,120,0)');
  x2.fillStyle = gr; x2.fillRect(0, 0, 256, 256); const tx = new THREE.CanvasTexture(cv); tx.colorSpace = THREE.SRGBColorSpace;
  const sun = new THREE.Sprite(new THREE.SpriteMaterial({ map: tx, fog: false, depthWrite: false, transparent: true, blending: THREE.AdditiveBlending }));
  sun.position.copy(sunDir).multiplyScalar(2350); sun.scale.set(900, 900, 1); sun.renderOrder = -9; g.add(sun);
  sun.visible = time !== 'night'; if (time === 'noon') sun.scale.set(300, 300, 1);
  // (2026-11-07, light: a wide soft haze round the sun, lying along the horizon -- the evening's glow over the peaks)
  const cv2 = typeof document === 'undefined' ? new OffscreenCanvas(256, 256) : document.createElement('canvas'); cv2.width = cv2.height = 256; const x3 = cv2.getContext('2d'), gr2 = x3.createRadialGradient(128, 128, 0, 128, 128, 128);
  gr2.addColorStop(0, 'rgba(255,214,150,0.55)'); gr2.addColorStop(0.3, 'rgba(255,186,130,0.28)'); gr2.addColorStop(0.65, 'rgba(250,160,130,0.08)'); gr2.addColorStop(1, 'rgba(240,150,130,0)');
  x3.fillStyle = gr2; x3.fillRect(0, 0, 256, 256); const tx2 = new THREE.CanvasTexture(cv2); tx2.colorSpace = THREE.SRGBColorSpace;
  const haloS = new THREE.Sprite(new THREE.SpriteMaterial({ map: tx2, fog: false, depthWrite: false, transparent: true, blending: THREE.AdditiveBlending }));
  haloS.position.copy(sunDir).multiplyScalar(2300); haloS.scale.set(3400, 1500, 1); haloS.renderOrder = -9; g.add(haloS);
  haloS.visible = time === 'dusk';
  // (a few long soft clouds in the sky)
  const Gs = new Grid(24, 0);
  if (!cached) for (let n = 0; n < 9; n++) { const cx = -1600 + 3400 * hash(n, 0, 0, 77), cy = 650 + 500 * hash(n, 1, 0, 77), cz = -1900 + 400 * hash(n, 2, 0, 77), w = 260 + 300 * hash(n, 3, 0, 77);
    Gs.fill(cx - w, cy - 40, cz - 80, cx + w, cy + 40, cz + 80, (x, y, z) => ((x - cx) / w) ** 2 + ((y - cy) / 40) ** 2 + ((z - cz) / 80) ** 2 < 0.6 + 0.5 * noise2(x / 90, z / 90, 78), C.cloud2); }
  const cg = cached ? readGeometry(cached[3]) : yield* meshGrid(Gs, null, [], L, { simple: true, amb: [1.0, 0.78, 0.82], sun: [0.25, 0.12, 0.05], ...farOpt });
  const cm = new THREE.Mesh(cg, new THREE.MeshBasicMaterial({ vertexColors: true, fog: false, transparent: true, opacity: 0.75, depthWrite: false })); cm.renderOrder = -8; g.add(cm);
  g.traverse(o => { o.matrixAutoUpdate = false; o.updateMatrix(); });
  scene.add(g); return g;
}

// (2026-11-07, light: a soft warm glow in the air round each lantern, bulb and lit window -- one draw call, points sized
//  in the world, added on top; never in the way of a click)
function makeGlow(lights) {
  const pos = [], size = [], alpha = [];
  for (const l of lights) if (l.g) { pos.push(...l.p); size.push(l.g); alpha.push(l.ga || 0.7); }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  geo.setAttribute('size', new THREE.Float32BufferAttribute(size, 1));
  geo.setAttribute('alpha', new THREE.Float32BufferAttribute(alpha, 1));
  geo.computeBoundingSphere();
  const mat = new THREE.ShaderMaterial({
    uniforms: { scale: { value: 400 } }, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    vertexShader: `attribute float size; attribute float alpha; uniform float scale; varying float vA;
      void main() { vec4 mv = modelViewMatrix * vec4(position, 1.0); gl_Position = projectionMatrix * mv; vA = alpha;
        gl_PointSize = min(2.0 * size * scale / max(-mv.z, 0.1), 512.0); }`,
    fragmentShader: `varying float vA;
      void main() { float r = length(gl_PointCoord - 0.5) * 2.0; if (r > 1.0) discard;
        float k = (exp(-r * r * 5.0) - 0.0067) * vA; gl_FragColor = vec4(vec3(1.0, 0.72, 0.36) * k, 1.0); }`,
  });
  const pts = new THREE.Points(geo, mat); pts.name = 'yard:glow'; pts.renderOrder = 5; pts.raycast = () => {};
  const v = new THREE.Vector2();
  pts.onBeforeRender = (renderer, scene, camera) => { renderer.getDrawingBufferSize(v); mat.uniforms.scale.value = v.y * 0.5 * camera.projectionMatrix.elements[5]; };
  return pts;
}

// (2026-11-08: clear glass -- one faint see-through sheet per pane, both sides, drawn after the blocks; the light baked
//  through it (it is not in the occlusion), and clicks and rays pass it, as the eye does)
function makeGlass(panes) {
  const pos = [], idx = [];
  for (const P of panes) { const n = pos.length / 3;
    for (const [a, y] of [[P.a0, P.y0], [P.a1, P.y0], [P.a1, P.y1], [P.a0, P.y1]]) pos.push(...(P.alongX ? [a, y, P.c] : [P.c, y, a]));
    idx.push(n, n + 1, n + 2, n, n + 2, n + 3); }
  const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); geo.setIndex(idx);
  const mesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: '#d8ecf2', transparent: true, opacity: 0.14, depthWrite: false, side: THREE.DoubleSide }));
  mesh.renderOrder = 4; mesh.raycast = () => {}; mesh.matrixAutoUpdate = false;
  // (in a group of its own: the yard group's meshes are the baked tiles, each with its three times' colours)
  const g = new THREE.Group(); g.name = 'yard:glass'; g.add(mesh); return g;
}

// ======== putting it together ========
// Route an object's original voxel recipe to its own grids; leave its appearance unchanged.
function splitFurniture(grids, lights, items) {
  let firstLight = 0;
  return {
    begin() { firstLight = lights.length; for (const g of grids) g.target = new Grid(g.s, g.oy); },
    end(id, label, rect, base, extra = {}) {
      const item = { id, label, rect, base, grids: grids.map(g => g.target), lights: lights.slice(firstLight), ...extra };
      for (const g of grids) g.target = null;
      for (const l of item.lights) l.prop = id;
      items.push(item); return item;
    },
  };
}
// Yield between batches once a frame's work reaches 5 ms. Results stay detached until complete.
export async function bakeSteps(steps, budget = 5) {
  let start = performance.now();
  const worker = typeof document === 'undefined';
  for (;;) {
    const next = steps.next();
    if (next.done) return next.value;
    if (!worker && (next.value === 'frame' || performance.now() - start >= budget)) { await new Promise(requestAnimationFrame); start = performance.now(); }
  }
}
function tiles(G) {
  const groups = new Map(), span = 128 / G.s;
  for (const [key, cells] of G.ch) {
    const x = Math.floor(key / 16777216) - 2048, z = key % 4096 - 2048;
    const tx = Math.floor(x * 16 / span), tz = Math.floor(z * 16 / span), name = tx + ',' + tz;
    if (!groups.has(name)) { const tile = new Grid(G.s, G.oy); tile.get = G.get.bind(G); tile.bounds = [tx * 128, tz * 128, (tx + 1) * 128, (tz + 1) * 128]; groups.set(name, tile); }
    groups.get(name).ch.set(key, cells);
  }
  return [...groups.values()];
}
export function makeWorld(scene, FURN, options = {}) { return bakeSteps(buildWorld(scene, FURN, options)); }
function* buildWorld(scene, FURN, { seed, layout, roomPhase2, previewRoom } = {}) {
  const t0 = performance.now(), W = WORLD, lights = [];
  for (const [name, [hex, jitter, options]] of Object.entries(ROOM_COLORS)) if (!C[name]) C[name] = pal(name, hex, jitter, options);
  // (the room files' own quilt and curtain colours -- fixed names and order, so the cache restores the same palette)
  for (const [name, [hex, jitter]] of Object.entries(roomPalette())) if (!C[name]) C[name] = pal(name, hex, jitter);
  const readGrid = r => Object.assign(new Grid(r.s, r.oy), { ch: new Map(r.ch) });
  const writeGrid = g => ({ s: g.s, oy: g.oy, ch: [...g.ch] });
  if (seed) PAL.splice(0, PAL.length, ...seed.recipe.palette);
  const G05 = new Grid(0.5, 0), G1 = new Grid(1, -0.6), G2 = new Grid(2, 0), G4 = new Grid(4, 0), G2F = new Grid(2, -0.6);
  const recipe = seed ? seed.recipe : yield* (function* () {
  const items = [], split = splitFurniture([G1, G05], lights, items);
  yield* makeGround(G2, G1, G05, W); yield;
  const house = makeHouse(G1, G2, G05, W, lights, G2F); yield;
  const tree = yield* makeTree(G2, G4, G05, W, lights); yield;
  makeCliff(G4, W); yield;
  const foot = [];
  yield* makePond(G1, G2, G05, W, lights, foot, split); yield; makeBridge(G05, W, lights); yield;
  makeFence(G1, G05, W, lights); yield; foot.push(...makeFlowers(G05, G1, W).foot); yield; foot.push(...makeInterior(G05, G1, W, lights, split).foot); yield;
  makeRooms({ G1, G05 }, C, W, lights, split, { phase2: roomPhase2, onlyRoom: previewRoom }); yield;
  return { grids: [G2, G1, G4, G05, G2F].map(writeGrid), items: items.map(p => ({ ...p, grids: p.grids.map(writeGrid) })),
    house, tree: [tree.foot.min.toArray(), tree.foot.max.toArray()], foot, lights, palette: PAL.slice() };
  })();
  const grids = recipe.grids.map(readGrid), items = recipe.items.map(({ grids, ...p }) => ({ ...structuredClone(p), grids: grids.map(readGrid) }));
  const house = recipe.house, tree = { foot: { min: new THREE.Vector2(...recipe.tree[0]), max: new THREE.Vector2(...recipe.tree[1]) } }, foot = recipe.foot;
  if (seed) lights.push(...recipe.lights);
  const t1 = performance.now();
  // (light it: the coarse map of what blocks light, then each grid's faces)
  const g = W.ground;
  // (2026-11-08: north to -540, past the cliff now 4 m further back, so it still shades itself)
  // (2026-11-08: west to -740, past the cliff now moved beside the house)
  const occ = new Occ({ x0: Math.min(-740, g.x0 - 32), x1: Math.max(260, g.x1 + 32), y0: -60, y1: 290, z0: Math.min(-540, g.z0 - 32), z1: Math.max(200, g.z1 + 32) });
  if (seed) occ.a = seed.occlusion;
  else for (const G of grids) yield* occ.mark(G);
  const fixedOcclusion = seed ? seed.fixedOcclusion : occ.a.slice();
  if (!seed) for (const item of items) for (const grid of item.grids) yield* occ.mark(grid, fixtureMatrix(item));
  if (seed) occ.top = seed.top; else yield* occ.finish();
  const group = new THREE.Group(); group.name = 'yard';
  const mat = swayMaterial();
  const fixedLights = lights.filter(l => !l.prop);
  // (faces never seen from above the ground: turned down near or under it, and the hill's sides turned in under the lawn)
  // (2026-11-08: and the undersides of the balconies, over the slope -- seen only from inside the cloud; and the
  //  ceilings' tops, under the roof)
  const cull = (x, y, z, nx, ny, nz) => (ny < 0 && y < 2) || (y < -7.5 && onHill(W, x + nx * 4, z + nz * 4)) || (ny < 0 && y < W.house.floor && z < W.house.z0) ||
    (ny > 0 && house.ceilings.some(c => Math.abs(y - c.y) < 0.01 && inRect(c.r, x, z)));
  let tris = 0;
  const terrainBake = [];
  // (2026-11-08: the rooms' own paint -- see the liner in makeHouse. The blocks are white and carry their room; the
  //  colour is multiplied into the baked light at run time, so changing a room's colour never rebuilds the house and the
  //  shared walls, the doorways and the walking blocks stay as they are.)
  //  `base` is the baked light exactly as it came -- fresh from meshGrid, or from the cache, which never holds a room's
  //  paint (see writeLinen). So one capture is one colour: setting the same colour twice cannot multiply twice, and a
  //  cached tile serves any colour. Nothing here reads `yardAlbedo` any more: dynamicLights takes it off the meshes no
  //  lamp reaches, so a capture after the first frame would have found it gone.
  const linenColors = {}, linenMeshes = [];
  const linenEntry = (mesh, g = mesh.geometry) => {
    const room = g.attributes.yardRoom; if (!room) return null;
    const verts = []; for (let v = 0; v < room.count; v++) if (room.array[v]) verts.push(v);
    if (!verts.length) return null;
    const base = {};
    for (const [time, attr] of Object.entries(g.userData.timeColors || {})) {
      const src = attr.array, dst = new Float32Array(verts.length * 3);
      for (const [n, v] of verts.entries()) for (let i = 0; i < 3; i++) dst[n * 3 + i] = src[v * 3 + i];
      base[time] = dst;
    }
    return { mesh, geometry: g, verts, base };
  };
  const captureLinen = (mesh, entry = linenEntry(mesh)) => {
    const prior = linenMeshes.findIndex(e => e.mesh === mesh);
    if (!entry) { if (prior >= 0) linenMeshes.splice(prior, 1); return; }
    if (prior >= 0) linenMeshes[prior] = entry; else linenMeshes.push(entry);
  };
  // (what the cache gets: the same tile with the rooms' faces put back to `base`, so the colour on screen is never
  //  written down -- a save made while one colour is set loads correctly under any other. Copies only the flagged tiles.)
  const writeLinen = mesh => {
    const row = writeGeometry(mesh.geometry), entry = linenMeshes.find(e => e.mesh === mesh);
    if (!entry) return row;
    for (const [time, attr] of Object.entries(row.times)) {
      const base = entry.base[time]; if (!base) continue;
      const copy = attr.array.slice();
      for (const [n, v] of entry.verts.entries()) for (let i = 0; i < 3; i++) copy[v * 3 + i] = base[n * 3 + i];
      row.times[time] = { ...attr, array: copy };
      if (row.attributes.color && row.attributes.color.array === attr.array) row.attributes.color = row.times[time];
    }
    return row;
  };
  const paintLinen = entry => {
    if (entry) {
      const { geometry, verts, base } = entry, room = geometry.attributes.yardRoom;
      for (const [time, attr] of Object.entries(geometry.userData.timeColors || {})) {
        const src = base[time], dst = attr.array; if (!src) continue;
        for (const [n, v] of verts.entries()) { const c = linenColors[room.array[v]];
          for (let i = 0; i < 3; i++) dst[v * 3 + i] = c ? src[n * 3 + i] * c[i] : src[n * 3 + i]; }
        attr.needsUpdate = true;
      }
    }
  };
  let linenVersion = 0;
  const paintLinens = () => { linenVersion++; linenMeshes.forEach(paintLinen); };
  let linenPaintPending = false;
  const paintSoon = () => { if (linenPaintPending) return; linenPaintPending = true;
    queueMicrotask(() => { linenPaintPending = false; paintLinens(); }); };
  let terrainIndex = 0;
  const roomBoxes = (house.liners || []).map(l => l.box);
  const nearRooms = grid => !grid.bounds || roomBoxes.some(([x0, z0, x1, z1]) =>
    grid.bounds[0] < x1 && grid.bounds[2] > x0 && grid.bounds[1] < z1 && grid.bounds[3] > z0);
  const terrainGrids = seed?.view ? seed.terrainMeta.map(grid => ({ G: grid, grid })) : grids.flatMap(G => tiles(G).map(grid => ({ G, grid })));
  for (const { G, grid } of terrainGrids) {
    const rooms = nearRooms(grid);
    const geo = seed ? readGeometry(seed.terrain[terrainIndex++]) : yield* meshGrid(grid, occ, fixedLights, W.sun, { cull, times: 'dusk', rooms }); tris += geo.index.count / 3;
    const mesh = new THREE.Mesh(geo, mat); mesh.name = 'yard:' + G.s; mesh.matrixAutoUpdate = false; group.add(mesh);
    terrainBake.push({ grid, mesh, rooms }); captureLinen(mesh); yield;
  }
  group.add(makeGlow(lights.filter(l => !l.prop)));
  group.add(makeGlass(house.panes));
  group.matrixAutoUpdate = false;
  const farTimes = {};
  farTimes.dusk = yield* makeFar(new THREE.Group(), W, 'dusk', seed?.far.dusk);
  if (seed?.timesReady) for (const time of ['noon', 'night']) farTimes[time] = yield* makeFar(new THREE.Group(), W, time, seed.far[time]);
  let far = farTimes.dusk;
  scene.background = new THREE.Color('#f2b9a8');
  scene.fog = new THREE.Fog('#efb6a6', 650, 2300);
  // (what stands on the floor, walked round: the house's walls in pieces split at the doorways, its posts (kept as
  //  separate pieces -- the way-finding goes round one box at a time), the tree's trunk)
  const box = (x0, z0, x1, z1) => FURN.push({ min: new THREE.Vector2(x0, z0), max: new THREE.Vector2(x1, z1) });
  for (const [x0, z0, x1, z1] of house.blocks) box(x0, z0, x1, z1);
  FURN.push(tree.foot);
  for (const [x0, z0, x1, z1] of foot) box(x0, z0, x1, z1);   // (second part: the pond, the waterfall's rocks, the parasol and loungers, the things in the house)
  // (for standAt: the same walls, posts, trunk and footprints, but not the boxes round the water nor the bridge's)
  const T = tree.foot;
  STAND.blocks = [...house.blocks, [T.min.x, T.min.y, T.max.x, T.max.y], ...foot.filter(b => !b.water && !b.bridge)];
  const furnitureBake = [], checkedRoomLayout = items.some(item => item.placement);
  for (const item of items) {
    const [x0, z0, x1, z1] = item.rect, origin = new THREE.Vector3((x0 + x1) / 2, item.base, (z0 + z1) / 2);
    item.object = new THREE.Group(); item.object.name = item.id; item.object.position.copy(origin);
    for (const [i, grid] of item.grids.entries()) {
      const geo = seed ? readGeometry(seed.furniture[item.id][i]) : yield* meshGrid(grid, occ, fixedLights, W.sun, { times: 'dusk', matrix: fixtureMatrix(item) }); tris += geo.index.count / 3;
      if (!seed) geo.translate(-origin.x, -origin.y, -origin.z); item.object.add(new THREE.Mesh(geo, mat)); yield;
    }
    if (item.lights.length) { const glow = makeGlow(item.lights); glow.position.copy(origin).negate(); item.object.add(glow); }
    furnitureBake.push({ item, origin, grids: item.grids, meshes: item.object.children.filter(o => o.isMesh) });
    if (!checkedRoomLayout) { delete item.grids; delete item.lights; }
  }
  scene.add(group, far, ...items.map(p => p.object)); group.updateMatrixWorld(true);
  const props = makeYardProps({ scene, items, W, FURN, blocks: STAND.blocks, floorAt: (x, z) => floorAt(W, x, z), layout,
    placement: seed?.view ? seed.placement : undefined });
  // The gate snapshots occupied extrema before render-only items release their source grids.
  if (checkedRoomLayout) for (const item of items) { delete item.grids; delete item.lights; }
  bindRoomFixtures(props, items, makeGlass);
  // (2026-11-09: a room's paint is its own file's. Every saved door, curtain or lamp writes the rooms' colours down with
  //  it, so a save made before an owner changed their file kept the old colour over the new one -- four rooms alike.
  //  The save's format stays as it is; its colour is followed only once set on purpose here (setRoom, which says so
  //  with yard-state-changed). A reset puts the files' colours back into the state itself)
  const ownColors = Object.fromEntries(ROOM_DEFAULTS.map(r => [r.id, r])), chosen = new Set();
  const paintRoom = (n, room) => {
    const own = chosen.has(room.id) ? room : ownColors[room.id];
    const wall = new THREE.Color(own.wallColor), dado = new THREE.Color(own.accentColor);
    linenColors[n] = [wall.r, wall.g, wall.b]; linenColors[n + 4] = [dado.r, dado.g, dado.b];
    paintSoon();
  };
  for (let n = 1; n <= 4; n++) props.bindRoom(`room-${n}`, room => paintRoom(n, room));
  const repaintRooms = () => props.snapshot().rooms.forEach(room => paintRoom(Number(room.id.slice(5)), room));
  addEventListener('yard-state-changed', e => { if (e.detail?.section !== 'rooms') return; chosen.add(e.detail.id); repaintRooms(); });
  const litMeshes = [...terrainBake.map(b => b.mesh), ...furnitureBake.flatMap(b => b.meshes)];
  const dynamicLights = makeDynamicLights(scene, litMeshes, mat, occ);
  for (const b of furnitureBake) for (const l of lights.filter(l => l.prop === b.item.id && l.r)) {
    const lamp = dynamicLights.add(b.item.id, { ...l, object: b.item.object, p: new THREE.Vector3(...l.p).sub(b.origin).toArray() });
    const power = lamp.k;
    props.bindFixture({ id: b.item.id, kind: 'lamp', enabled: true, brightness: 1 }, state => { lamp.enabled = state.enabled; lamp.k = power * state.brightness; });
  }
  STAND.props = props;
  const info = { build: Math.round(t1 - t0), light: Math.round(performance.now() - t1), tris, lights: lights.length };
  console.log('yard built', info);
  let committed = props.snapshot();
  // A cold recipe is baked at its original positions with fixtures open, even when load() already applied a save.
  const bakedLayout = { ...props.initial, fixtures: committed.fixtures.map(f => f.kind === 'lamp' ? f : { ...f, open: true }) };
  let lighting = seed ? { ...seed.lighting, time: 'dusk' } : { time: 'dusk', ms: info.light, layout: JSON.stringify(bakedLayout), tiles: terrainBake.length };
  let timesReady = !!seed?.timesReady, preparing;
  function prepareTimes(renderer, camera) {
    if (timesReady) return Promise.resolve();
    if (preparing) return preparing;
    // The entrance only builds dusk. Refine its merged faces together with the other
    // two times offscreen; a single-time merge may cross another sun's shadow edge.
    preparing = bakeSteps((function* () {
      const replacements = [];
      try {
        for (const { grid, mesh, rooms } of terrainBake)
          replacements.push([mesh, yield* meshGrid(grid, occ, fixedLights, W.sun, { cull, times: true, rooms })]);
        for (const b of furnitureBake) for (const [i, grid] of b.grids.entries()) {
          const geo = yield* meshGrid(grid, occ, fixedLights, W.sun, { times: true, matrix: fixtureMatrix(b.item, props.snapshot().fixtures.find(f => f.id === b.item.fixtureId)?.open) });
          geo.translate(-b.origin.x, -b.origin.y, -b.origin.z); replacements.push([b.meshes[i], geo]);
        }
        for (const time of ['noon', 'night']) farTimes[time] = yield* makeFar(new THREE.Group(), W, time);
        if (renderer) {
          const meshes = replacements.map(([mesh, geometry]) => ({ geometry, material: mesh.material }));
          for (const farScene of Object.values(farTimes)) farScene.traverse(o => { if (o.isMesh || o.isSprite) meshes.push(o); });
          yield* warmTimeBuffers(renderer, camera, meshes);
        }
        for (const [mesh, geo] of replacements) { mesh.geometry.dispose(); mesh.geometry = geo; captureLinen(mesh); }
        paintLinens();
        info.tris = litMeshes.reduce((n, mesh) => n + mesh.geometry.index.count / 3, 0);
        timesReady = true;
      } catch (e) { for (const [, geo] of replacements) geo.dispose(); throw e; }
    })(), 2);
    return preparing;
  }
  const warmed = new WeakSet();
  function* warmTimeBuffers(renderer, camera, meshes) {
    const offscreen = new THREE.Scene(); offscreen.fog = scene.fog;
    const proxy = new THREE.Mesh(), sprite = new THREE.Sprite(); proxy.frustumCulled = sprite.frustumCulled = false;
    offscreen.add(proxy, sprite);
    const target = new THREE.WebGLRenderTarget(1, 1);
    try {
      for (const mesh of meshes) {
        if (mesh.isSprite) {
          if (warmed.has(mesh.material)) continue;
          proxy.visible = false; sprite.visible = true; sprite.material = mesh.material;
          const previous = renderer.getRenderTarget();
          try { renderer.setRenderTarget(target); renderer.render(offscreen, camera); }
          finally { renderer.setRenderTarget(previous); }
          warmed.add(mesh.material);
          yield 'frame'; continue;
        }
        proxy.visible = true; sprite.visible = false;
        const geometry = mesh.geometry;
        for (const color of Object.values(geometry.userData.timeColors || { current: geometry.attributes.color })) {
          if (warmed.has(color)) continue;
          const current = geometry.attributes.color;
          const previous = renderer.getRenderTarget();
          try {
            geometry.setAttribute('color', color); proxy.geometry = geometry; proxy.material = mesh.material;
            renderer.setRenderTarget(target); renderer.render(offscreen, camera);
          } finally { geometry.setAttribute('color', current); renderer.setRenderTarget(previous); }
          warmed.add(color);
          yield 'frame'; // GPU uploads need a frame even when CPU submission was cheap.
        }
      }
    } finally { target.dispose(); }
  }
  function warmTimes(renderer, camera) {
    const meshes = [...litMeshes];
    for (const group of Object.values(farTimes)) group.traverse(o => { if (o.isMesh || o.isSprite) meshes.push(o); });
    return bakeSteps(warmTimeBuffers(renderer, camera, meshes), 2);
  }
  async function prepareLinens(replacements, renderer, camera, farScenes) {
    const entries = new Map();
    await bakeSteps((function* () {
      for (const [mesh, geo] of replacements) { entries.set(mesh, linenEntry(mesh, geo)); yield; }
    })(), 2);
    let version;
    do {
      version = linenVersion;
      await bakeSteps((function* () {
        for (const entry of entries.values()) { paintLinen(entry); yield; }
        if (renderer) {
          const meshes = replacements.map(([mesh, geometry]) => ({ geometry, material: mesh.material }));
          for (const farScene of farScenes) farScene.traverse(o => { if (o.isMesh || o.isSprite) meshes.push(o); });
          yield* warmTimeBuffers(renderer, camera, meshes);
        }
      })(), 2);
      if (version !== linenVersion) for (const [, geo] of replacements)
        for (const color of Object.values(geo.userData.timeColors || {})) warmed.delete(color);
    } while (version !== linenVersion);
    return entries;
  }
  const saveLayout = () => {
    committed = props.snapshot();
    if (shapeKey(JSON.parse(lighting.layout)) === shapeKey(committed)) lighting.layout = JSON.stringify(committed);
  };
  addEventListener('yard-layout-changed', saveLayout);
  addEventListener('yard-state-changed', saveLayout);
  props.ready.then(saveLayout);
  function shapeKey(layout) { return JSON.stringify([layout.items,
    (layout.fixtures || []).filter(f => f.kind !== 'lamp').sort((a, b) => a.id.localeCompare(b.id))]); }
  const matrixAt = (b, row, layout) => b.item.fixtureId ? fixtureMatrix(b.item, layout.fixtures?.find(f => f.id === b.item.fixtureId)?.open) :
    new THREE.Matrix4().makeRotationY(row.rotation * Math.PI / 180)
      .setPosition(...row.position).multiply(new THREE.Matrix4().makeTranslation(-b.origin.x, -b.origin.y, -b.origin.z));
  for (const b of furnitureBake) {
    b.box = new THREE.Box3();
    for (const mesh of b.meshes) { mesh.geometry.computeBoundingBox(); b.box.union(mesh.geometry.boundingBox); }
    b.box.translate(b.origin);
  }
  const overlaps = (a, b) => a[0] <= b[2] && a[2] >= b[0] && a[1] <= b[3] && a[3] >= b[1];
  // Include sky rays, roof coverage, the full shadow down to the occupancy floor, and moved lamps.
  function affected(before, after, T) {
    const regions = [];
    for (const b of furnitureBake) {
      const old = before.items.find(r => r.id === b.item.id), row = after.items.find(r => r.id === b.item.id);
      const state = layout => layout.fixtures?.find(f => f.id === b.item.fixtureId);
      if (JSON.stringify(old) === JSON.stringify(row) && JSON.stringify(state(before)) === JSON.stringify(state(after))) continue;
      for (const [r, layout] of [[old, before], [row, after]]) {
        const matrix = matrixAt(b, r, layout), box = b.box.clone().applyMatrix4(matrix);
        const reach = T.sun.some(v => v > 0) ? Math.min(320, Math.max(0, box.max.y - occ.b.y0) / T.dir.y) : 0;
        const dx = -T.dir.x * reach, dz = -T.dir.z * reach;
        regions.push([box.min.x + Math.min(0, dx) - 46, box.min.z + Math.min(0, dz) - 46,
          box.max.x + Math.max(0, dx) + 46, box.max.z + Math.max(0, dz) + 46]);
        for (const light of lights.filter(l => l.prop === b.item.id && l.r)) {
          const p = new THREE.Vector3(...light.p).applyMatrix4(matrix);
          regions.push([p.x - light.r, p.z - light.r, p.x + light.r, p.z + light.r]);
        }
      }
    }
    return regions;
  }
  let lastChanged = new Set();
  async function relight(time) {
    if (!Object.hasOwn(WORLD_TIMES, time)) throw new Error('请选择正午、黄昏或夜');
    const start = performance.now(), full = false;
    // Dusk remains immediately usable while the initial background cache is pending.
    if (!timesReady && time === lighting.time && lighting.layout === JSON.stringify(committed)) return lighting;
    await prepareTimes();
    let calculated = JSON.parse(lighting.layout), target = committed, tileCount = 0;
    const replacements = new Map();
    try {
      // A committed move during a bake patches its old/new neighbourhood in the detached result.
      // Preview transforms are never read, so canceling a preview cannot leave a baked ghost.
      do {
        const layout = target, regions = Object.values(WORLD_TIMES).flatMap(T => affected(calculated, layout, T));
        const transforms = new Map(furnitureBake.map(b => [b.item.id, matrixAt(b, layout.items.find(r => r.id === b.item.id), layout)]));
        if (regions.length) await bakeSteps((function* () {
          occ.a.set(fixedOcclusion); yield;
          for (const b of furnitureBake) for (const grid of b.grids) yield* occ.mark(grid, transforms.get(b.item.id));
          yield* occ.finish();
          const opt = { times: true };
          const stage = (mesh, geo) => { replacements.get(mesh)?.dispose(); replacements.set(mesh, geo); };
          for (const { grid, mesh, rooms } of terrainBake) if (regions.some(r => overlaps(r, grid.bounds))) {
            stage(mesh, yield* meshGrid(grid, occ, fixedLights, W.sun, { cull, ...opt, rooms })); tileCount++;
          }
          for (const b of furnitureBake) {
            const matrix = transforms.get(b.item.id), box = b.box.clone().applyMatrix4(matrix);
            if (!regions.some(r => overlaps(r, [box.min.x, box.min.z, box.max.x, box.max.z]))) continue;
            for (const [i, grid] of b.grids.entries()) {
              const geo = yield* meshGrid(grid, occ, fixedLights, W.sun, { ...opt, matrix });
              geo.translate(-b.origin.x, -b.origin.y, -b.origin.z); stage(b.meshes[i], geo);
            }
          }
        })());
        calculated = layout; target = committed;
      } while (JSON.stringify(calculated) !== JSON.stringify(target));
      // Publish all geometry, sky and live lights together, with no yield in this section.
      lastChanged = new Set(replacements.keys());
      for (const [mesh, geo] of replacements) { mesh.geometry.dispose(); mesh.geometry = geo; captureLinen(mesh); }
      if (replacements.size) { paintLinens(); dynamicLights.setOcclusion(occ); }
      for (const mesh of litMeshes) mesh.geometry.setAttribute('color', mesh.geometry.userData.timeColors[time]);
      if (far !== farTimes[time]) { scene.remove(far); far = farTimes[time]; scene.add(far); }
      const T = WORLD_TIMES[time];
      scene.background.set(time === 'dusk' ? '#f2b9a8' : T.fog); scene.fog.color.set(T.fog);
      lightForWorld(scene, time);
      info.tris = [...terrainBake.map(b => b.mesh), ...furnitureBake.flatMap(b => b.meshes)].reduce((n, mesh) => n + mesh.geometry.index.count / 3, 0);
      lighting = { time, ms: Math.round(performance.now() - start), layout: JSON.stringify(calculated), tiles: tileCount, full };
      return lighting;
    } catch (e) {
      for (const geo of replacements.values()) geo.dispose();
      throw e;
    }
  }
  const geometryState = (partial = false) => ({ terrain: terrainBake.map(b => !partial || lastChanged.has(b.mesh) ? writeLinen(b.mesh) : null),
    furniture: Object.fromEntries(furnitureBake.map(b => [b.item.id, b.meshes.map(m => !partial || lastChanged.has(m) ? writeGeometry(m.geometry) : null)])),
    far: Object.fromEntries(Object.entries(farTimes).map(([t, g]) => [t, g.children.filter(o => o.isMesh).map(m => writeGeometry(m.geometry))])),
    occlusion: occ.a, top: occ.top, lighting, timesReady });
  // relight publishes a ready cache first; this runs before the next draw. Only a
  // uniform changes per frame, never the yard's millions of baked colour values.
  function blendTime(from, to) {
    const previous = farTimes[from], next = farTimes[to], saved = [];
    for (const mesh of litMeshes) {
      const g = mesh.geometry;
      g.setAttribute('color', g.userData.timeColors[from]);
      g.setAttribute('yardNextColor', g.userData.timeColors[to]);
    }
    if (previous !== next) {
      scene.add(previous);
      for (const [group, old] of [[previous, true], [next, false]]) group.traverse(o => {
        if (!o.material) return;
        saved.push([o, o.renderOrder, o.material.opacity, o.material.depthWrite]);
        if (old) o.renderOrder -= 20;
        o.material.depthWrite = false;
      });
    }
    const A = WORLD_TIMES[from], B = WORLD_TIMES[to];
    const lights = scene.children.filter(o => o.isHemisphereLight || o.isDirectionalLight);
    const color = (a, b, u) => new THREE.Color(a).lerp(new THREE.Color(b), u);
    function step(u) {
      mat.userData.timeBlend.value = u;
      if (previous !== next) next.traverse(o => { if (o.material) o.material.opacity = saved.find(r => r[0] === o)[2] * u; });
      scene.background.copy(color(from === 'dusk' ? '#f2b9a8' : A.fog, to === 'dusk' ? '#f2b9a8' : B.fog, u));
      scene.fog.color.copy(color(A.fog, B.fog, u));
      for (const light of lights) {
        if (light.isHemisphereLight) {
          light.color.copy(color(A.hemi, B.hemi, u)); light.groundColor.copy(color(A.ground, B.ground, u));
          light.intensity = THREE.MathUtils.lerp(A.intensity, B.intensity, u);
        } else {
          light.color.copy(color(A.direct, B.direct, u)); light.intensity = THREE.MathUtils.lerp(A.power, B.power, u);
          light.position.copy(A.dir).lerp(B.dir, u).multiplyScalar(100);
        }
      }
    }
    step(0);
    return { step, finish() {
      step(1); mat.userData.timeBlend.value = 0;
      for (const mesh of litMeshes) {
        mesh.geometry.setAttribute('color', mesh.geometry.userData.timeColors[to]);
        mesh.geometry.deleteAttribute('yardNextColor');
      }
      if (previous !== next) scene.remove(previous);
      for (const [o, order, opacity, depthWrite] of saved) { o.renderOrder = order; o.material.opacity = opacity; o.material.depthWrite = depthWrite; }
    } };
  }
  async function install(state, current = () => true, renderer, camera) {
    const replacements = [], newFar = {};
    await bakeSteps((function* () {
      for (const [i, b] of terrainBake.entries()) if (state.terrain[i]) { replacements.push([b.mesh, readGeometry(state.terrain[i])]); yield; }
      for (const b of furnitureBake) for (const [i, mesh] of b.meshes.entries()) if (state.furniture[b.item.id][i]) { replacements.push([mesh, readGeometry(state.furniture[b.item.id][i])]); yield; }
      for (const [time, data] of Object.entries(state.far)) if (!farTimes[time]) newFar[time] = yield* makeFar(new THREE.Group(), W, time, data);
    })(), 2);
    const entries = await prepareLinens(replacements, renderer, camera, Object.values(newFar));
    Object.assign(farTimes, newFar);
    if (!current()) { for (const [, geometry] of replacements) geometry.dispose(); return false; }
    for (const [mesh, geometry] of replacements) { mesh.geometry.dispose(); mesh.geometry = geometry; captureLinen(mesh, entries.get(mesh)); }
    occ.a = state.occlusion; occ.top = state.top; dynamicLights.setOcclusion(occ);
    timesReady = state.timesReady; lighting = state.lighting;
    const time = lighting.time;
    for (const mesh of litMeshes) mesh.geometry.setAttribute('color', mesh.geometry.userData.timeColors[time]);
    if (far !== farTimes[time]) { scene.remove(far); far = farTimes[time]; scene.add(far); }
    const T = WORLD_TIMES[time]; scene.background.set(time === 'dusk' ? '#f2b9a8' : T.fog); scene.fog.color.set(T.fog); lightForWorld(scene, time);
    info.tris = litMeshes.reduce((n, mesh) => n + mesh.geometry.index.count / 3, 0);
    return true;
  }
  return { exportState: () => ({ recipe, fixedOcclusion, terrainMeta: terrainBake.map(b => ({ s: b.grid.s, bounds: b.grid.bounds })), ...geometryState() }), geometryState, install,
    group, info, W, standAt, props, seats: props.seats, lies: props.lies, relight, blendTime, dynamicLights, prepareTimes, warmTimes,
    get timesReady() { return timesReady; },
    stepWind(seconds) { mat.userData.windTime.value = seconds; }, get lighting() { return lighting; },
    get layout() { return committed; }, get lightingPending() { return shapeKey(JSON.parse(lighting.layout)) !== shapeKey(committed); } };
}

// The people use live lights matching the yard's current bake.
export function lightForWorld(scene, time = 'dusk') {
  const T = WORLD_TIMES[time];
  scene.traverse(o => {
    if (o.isHemisphereLight) { o.color.set(T.hemi); o.groundColor.set(T.ground); o.intensity = T.intensity; }
    if (o.isDirectionalLight) { o.color.set(T.direct); o.intensity = T.power; o.position.copy(T.dir).multiplyScalar(100); }
  });
}
