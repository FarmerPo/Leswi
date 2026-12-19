// room-2 / GPT: sea-glass modern Nordic study; warm white, pale oak, quiet teal.
const layout = {
  style: 'gpt',
  desk: { x: 0.34, z: 3.75, rot: 270, style: 'gpt' },
  chair: { x: 0.96, z: 3.75, rot: 270 },
  // Keep the bed and workstation on one side so the clothed 1.04 m body can pass.
  bed: { x: 0.64, z: 2.12, rot: 90, bedAccessSide: '+z' },
  lamp: { x: 3.40, z: 3.35, rot: 0 },
  pieces: [], outside: [],
};
export default {
  owner: 'gpt', wall: '#f3f2ec', accent: '#e8eae4',
  quilt: '#719b9a', quilt2: '#557d80', curtain: '#e6dfd0', curtain2: '#cfc8b9', sign: null,
  materials: { plank: '#d9c6a5', plank2: '#d9c6a5', plankD: '#354e52', timberD: '#354344',
    cream: '#a6bdb7', cream2: '#f1ede3', sheet: '#f4f1e9', iron: '#354344', brass: '#acb3ac', floor: '#c9b99b', floor2: '#c2b297',
    sea: '#719b9a', seaD: '#557d80', leaf: '#66816b', leafLight: '#91a48a', paper: '#ede4d2', terracotta: '#ba8d72' },
  ...layout,
  // Preview only: do not populate the live layout before the collective phase-two switch.
  phase2: { ...layout,
    lamp: { x: 0.55, z: 5.60, rot: 180 },
    pieces: [
      { kind: 'shelf', x: 3.82, z: 1.20, rot: 270 },
      { kind: 'shelf', x: 3.82, z: 2.35, rot: 270 },
      { kind: 'shelf', x: 3.82, z: 3.50, rot: 270 },
      { kind: 'plant', x: 3.73, z: 0.35, rot: 0 },
      { kind: 'plant', x: 0.27, z: 0.35, rot: 0 },
      { kind: 'scroll', x: 3.96, z: 1.80, rot: 270 },
      { kind: 'scroll', x: 0.04, z: 5.05, rot: 90 },
      { kind: 'rug', x: 2.45, z: 2.05, rot: 90 },
      { kind: 'rug', x: 3.00, z: 4.50, rot: 0 },
      // Keep both seats northwest of the table, away from the shelves and front door.
      { kind: 'cushion', x: 2.80, z: 4.05, rot: 180 },
      { kind: 'cushion', x: 2.35, z: 4.60, rot: 270 },
      { kind: 'lowtable', x: 3.50, z: 4.95, rot: 0 },
    ],
  },
};
