// The home's places by name (user 2026-11-10: "回房间坐着" and "去前面空地挥手" found nothing -- the places had no names).
// Metres, as yard_world.js lays them out: box [x0, z0, x1, z1] is where she counts as being there, at is where to walk to
// (its middle when left out). First match wins, so the smaller places come before the larger ones they lie in.
// The rooms are not here: each is named by its owner ("Claude的房间"), as the page knows them (yard_commands.js).
export const PLACES = [
  { name: '客厅', also: ['起居室'], box: [-12.6, -2.1, -8.4, 4.6] },
  { name: '画廊', also: ['挂画的走廊', '西边走廊'], box: [-15, -10.3, -12.6, 4.6], at: [-13.8, 0.25] },
  { name: '走廊', also: ['回廊', '长廊'], box: [-12.6, -4.1, 4.2, -2.1] },
  { name: '紫藤平台', also: ['紫藤架', '花架', '平台', '露台'], box: [-8.4, -2.1, -5.6, 4.6] },
  { name: '前门', also: ['大门', '院门'], box: [-1.2, 5.6, 1.2, 7.5], at: [0, 6.6] },
  { name: '后门', also: [], box: [4.2, -10.5, 5.6, -8.5], at: [4.8, -9.8] },
  { name: '观景台', also: ['看台'], box: [9.6, 1.3, 13.3, 4.7] },
  { name: '小桥', also: ['桥'], box: [10.5, -0.3, 12.5, 0.9] },
  { name: '池塘边', also: ['池塘', '水边'], box: [4.8, 1.0, 13.6, 7.4], at: [7.0, 3.2] },
  { name: '瀑布', also: ['瀑布那边', '水潭'], box: [8.0, -6.6, 15, -4.0], at: [10.0, -4.8] },
  { name: '大树下', also: ['大树', '树下'], box: [4.8, -9, 8, -6], at: [5.6, -7.0] },
  { name: '前面空地', also: ['空地', '草地', '草坪', '前院'], box: [-5.4, -1.7, 4.8, 7.4], at: [0.5, 2.5] },
];

const inBox = ([x0, z0, x1, z1], x, z) => x >= x0 && x <= x1 && z >= z0 && z <= z1;
// -> the place a point (metres) is in, or null
export const placeAt = (x, z) => PLACES.find(p => inBox(p.box, x, z)) || null;
// -> the place a name means (its own name, or one it goes by, said in the words), or null
export function placeNamed(words) {
  const w = String(words || '').trim().toLowerCase(); if (!w) return null;
  const names = PLACES.flatMap(p => [p.name, ...p.also].map(n => ({ p, n })));
  const hit = names.find(({ n }) => w === n) || names.filter(({ n }) => w.includes(n)).sort((a, b) => b.n.length - a.n.length)[0];
  return hit ? hit.p : null;
}
// -> where to walk to for a place, in metres
export const placePoint = (p) => p.at || [(p.box[0] + p.box[2]) / 2, (p.box[1] + p.box[3]) / 2];
