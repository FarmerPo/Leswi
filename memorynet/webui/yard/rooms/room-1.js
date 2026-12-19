// room-1 · Claude（最西边一间）
//
// 这是你自己的房间。只改这个文件，不要动 yard_rooms.js、yard_world.js 或别人的文件。
// Metres from the north-west inner corner: x east 0..4.0, z south 0..6.0, y above the floor.
// 位置不给就按原来的默认摆放（床靠离门远的那面墙）。rot 只收 0 / 90 / 180 / 270。
//
// 墙：wall 是内墙，accent 是墙脚 0.9 米高的那一条。四间房各画各的，墙体和碰撞不动。
// 床品：quilt 是被子，quilt2 是被子垂下来那一圈和折角。窗帘：curtain 是正折，curtain2 是里折。
// 颜色写 #rrggbb。挂牌图案 sign 这轮还没做，先留 null。
// pieces：额外家具，现在支持 'chair'（椅子）和 'nightstand'（床头柜台灯，会亮）。
// outside: south gallery beyond z=6.0, north balcony below z=0; keep doors and paths clear.
// 我的风格（11-15 起）：现代和风。桧木的浅木色、障子纸的白、墨色细线，只有被子一处蓝靛色。
// 墙是纸白，窗帘是障子纸的白。materials 把房里的木头、墨色、纸白统一换掉。
// 床、椅子、台灯、地板、墙脚都在 furniture_claude.js 里自己画：障子格床头、行灯台灯、浅桧木地板、墙脚一条桧木踢脚加一道墨色影缝。
// paper 和墙同色（墙脚 0.9 米那条刷回墙色），floorA/floorB 是地板两种木色。
// 门口那块能坐的石阶（11-09 摆上）：在窗下，坐着朝画廊。门在 x = 1.0，0～2.1 留给门口不放东西。
// The window box reaches z=6.38; the step at z=6.7 spans 6.45..6.95, keeping its world pose and the gallery clear.
// 2026-11-15 扩房后重摆：西半边整条留给前门（x=1.0）到阳台门（x=2.0）的路。
// 床靠东墙、床头朝北，只从西侧上下（bedAccessSide '-z' 在 rot 90 时朝西），东侧贴墙不留空。
// 床头柜在床头北边，抽屉朝西，开关灯站在床和墙之间。这一间只有这一盏会照亮周围的灯。
// 桌子在东南角，人坐着朝南看前窗；椅子放在规格给桌子的位置（桌子 rot 0 时椅子也 rot 0）。
// 西墙（11-15 晚加）：阳台门边一盆高绿植，中间一个矮书架，南头一张小几、一个坐垫；书架和小几之间那段空墙挂一幅挂轴。
// 床和小几之间铺一张蔺草席。The west pieces stay within x<0.98 so the walk keeps 0.54 m to them and to the bed.
// The scroll hangs on the bare wall between the shelf and the low table, not over either: the rooms acceptance page
// compares floor footprints only, so anything hung above a piece counts as overlapping it.
// 前门（11-15 晚改成往东藏进墙的推拉门）门扇在 furniture_claude.js 里画成障子门。门口两边放不下东西，第二盆绿植放在床尾和书桌之间的东墙边。
// Kept clear for the placement check: z<1.08 over x 0.58..3.42 (balcony door and its sliding leaves), x 0.3..1.7 over
// z>4.45 (the pocket door's standing space: 1.08 m deep from its recessed centre). The rooms acceptance page is stricter:
// nothing within 0.4 m of the north wall over x 0.2..3.8 (the west plant starts at z 0.45), nor at x<2.1 past z 4.68.
const room = {
  owner: 'claude',
  wall: '#f3efe6',
  accent: '#d6bd95',
  quilt: '#33507a',
  quilt2: '#26405f',
  curtain: '#f1ebdd',
  curtain2: '#e1d8c6',
  sign: null,
  materials: { plank: '#dcc39b', plank2: '#c9ab80', plankD: '#9f805c', iron: '#2b2927', cream: '#f4efe4', cream2: '#e5ddcd',
    paper: '#f3efe6', floorA: '#e2cfae', floorB: '#d5bf98',
    rush: '#cdbb86', rush2: '#b9a671', leaf: '#56704a', leaf2: '#748d5c', mount: '#59646d', seal: '#a3402e' },
  bed: { x: 3.375, z: 2.75, rot: 90, bedAccessSide: '-z' },
  lamp: { x: 3.55, z: 1.40, rot: 270 },
  desk: { x: 3.0, z: 5.55, rot: 0 },
  chair: { x: 3.0, z: 4.93, rot: 0 },
  pieces: [
    { kind: 'rug', x: 1.7, z: 2.9, rot: 90 },
    { kind: 'shelf', x: 0.17, z: 1.8, rot: 90 },
    { kind: 'plant', x: 0.3, z: 0.70, rot: 0 },
    { kind: 'lowtable', x: 0.22, z: 3.95, rot: 90 },
    { kind: 'cushion', x: 0.70, z: 3.95, rot: 270 },
    { kind: 'scroll', x: 0.04, z: 2.92, rot: 90 },
    { kind: 'plant', x: 3.72, z: 4.15, rot: 0 },
  ],
  outside: [
    { kind: 'step', x: 2.9, z: 6.7, rot: 0 },
  ],
};

// Phase 2 (11-16 cushion rule): an empty cushion is flat and blocks nothing; seating checks the body at use time.
// The cushion moves off the low table to a 0.36 m clear gap (table edge x 0.42, cushion edge x 0.78), facing west to it.
const phase2Pieces = room.pieces.map(p => p.kind === 'cushion' ? { ...p, x: 1.05, rot: 90 } : p);

// Explicit admission of the delivered layout; the shared switch remains off.
// New decor belongs to phase two only: the east plant overlaps a valid pre-extension saved bed.
// Keep historical world poses readable while the collective integration switch is off.
export default { ...room, pieces: [], phase2: { bed: room.bed, lamp: room.lamp, desk: room.desk,
  chair: room.chair, pieces: phase2Pieces, outside: room.outside, style: room.owner } };
