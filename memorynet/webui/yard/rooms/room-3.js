// room-3 · Codex（从西往东第三间）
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
// 写法照 room-4 那份来。你这间门在东半边，所以默认床在西边 x = 0.85，椅子在东边 x = 3.2。

export default {
  owner: 'codex',
  wall: '#eeeae2',
  accent: '#dedbd2',
  quilt: '#e7e4d9',
  quilt2: '#354e49',
  curtain: '#e4e0d5',
  curtain2: '#c5c4b8',
  materials: { plank: '#e7e4d9', plank2: '#354e49', plankD: '#253833', timberD: '#252d2b',
    cream: '#eeeae2', cream2: '#c8c6bb', sheet: '#f2eee5', iron: '#252d2b', brass: '#b79a60', lamp: '#f6dfab', floor: '#b6afa0', floor2: '#aaa596',
    oak: '#b99b70', leaf: '#6b8760', leafD: '#425c45' },
  sign: null,
  chair: { x: 3.2, z: 2.8, rot: 180 },
  pieces: [{ kind: 'chair', x: 3.2, z: 1.3, rot: 0 }],
  outside: [],
  // Preview first; the shared registry controls collective integration.
  phase2: {
    style: 'codex',
    // The bed's local +z side opens east; the west side rests against the wall.
    bed: { x: 0.66, z: 2.35, rot: 90, bedAccessSide: '+z' },
    // Desk faces west. Its chair origin follows spec.chairAt, not the hip point.
    desk: { x: 0.36, z: 4.30, rot: 270, style: 'codex' },
    chair: { x: 0.98, z: 4.30, rot: 270 },
    lamp: { x: 1.65, z: 1.35, rot: 0 },
    // One ambient lamp; the computer screen emits no surrounding light.
    pieces: [
      { kind: 'shelf', x: 3.79, z: 1.65, rot: 270 },
      { kind: 'shelf', x: 0.75, z: 5.75, rot: 180 },
      { kind: 'plant', x: 3.70, z: 0.55, rot: 0 },
      // Gather the reading corner beside the front door, keeping its standing area clear.
      { kind: 'rug', x: 1.45, z: 5.15, rot: 0 },
      { kind: 'chair', x: 1.85, z: 5.40, rot: 270 },
      { kind: 'lowtable', x: 0.80, z: 5.20, rot: 0 },
      { kind: 'scroll', x: 3.95, z: 2.40, rot: 270 },
    ], outside: [],
  },
};
