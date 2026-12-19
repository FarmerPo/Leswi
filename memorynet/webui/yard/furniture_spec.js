// Furniture dimension candidate. Metres; origin at each piece's footprint centre on the floor.
// Desks/chairs: +z is the sitter/back side. Beds: head +x. Lamps: cabinet front +z.
// yaw=0 faces -z, as in motion.js.
// Only the framework imports this contract. A style draws cells, never interaction metadata.
const freeze = o => { if (o && typeof o === 'object') { Object.values(o).forEach(freeze); Object.freeze(o); } return o; };
export const FURNITURE_SPEC = freeze({
  version: 'furniture-candidate-3', status: '候选尺寸按用户要求写入；全身穿模、动作及正式接入待验',
  units: 'metres',
  calibration: ['座面支撑和衣物穿模', '坐下及起身全过程', '屏幕视线和可读性'],
  // Four is a shader slot count, NOT a measured frame-rate threshold.
  budgets: { dynamicLightsPerReceiver: 4, provisionalDynamicLightsPerRoom: 4,
    reportedTestedAdditionalCellsPerRoom: 32000, measuredRoomCellLimit: null },
  // Geometry tolerance only: half/coarse voxel rounding, never used to shrink a walking body.
  geometryTolerance: 0.02,
  // Codex measured the widest of the four clothed standing bodies (2026-11-15).
  // This is walking clearance, NOT approval of seated clothes or sit/stand motion.
  // Keep the unrounded maximum; 1.040 m was the three-decimal report.
  minimumBodyWidth: 0.44, bodyWidth: 1.0401842111527237, walkingMargin: 0.02,
  desk: {
    label: '桌子', footprint: [-0.60, -0.30, 0.60, 0.30],
    // Includes the seat, sitter and getting-up space, even with the chair moved away.
    collision: [-0.60, -0.30, 0.60, 1.52],
    envelope: [-0.60, 0, -0.30, 0.60, 0.78, 0.30], top: 0.74,
    seat: [0, 0.43, 0.68], stand: [0, 0, 1.22], yaw: 0,
    // Chair origin + its own hip offset must equal the desk-owned seat.
    chairAt: [0, 0, 0.62], computerAt: [0, 0, 0],
    hands: { left: [-0.16, 0.765, 0.26], right: [0.16, 0.765, 0.26] },
    screen: { position: [0, 1.03, -0.13], normal: [0, 0, 1] },
    surfaces: [{ label: '桌面', axis: 1, plane: 0.74, span: [-0.52, -0.24, 0.52, 0.24] }],
    empty: [
      { label: '膝腿空间', box: [-0.32, 0.05, -0.02, 0.32, 0.66, 0.50] },
      { label: '键盘上方手部空间', box: [-0.28, 0.80, 0.13, 0.28, 1.00, 0.37] },
      { label: '站立和起身空间', box: [-0.32, 0, 0.96, 0.32, 1.70, 1.52] },
    ],
  },
  computer: {
    label: '电脑', footprint: [-0.30, -0.28, 0.30, 0.30], collision: [-0.30, -0.28, 0.30, 0.30],
    envelope: [-0.30, 0.74, -0.28, 0.30, 1.30, 0.30],
    keyboard: { center: [0, 0.765, 0.24], bounds: [-0.24, 0.74, 0.18, 0.24, 0.765, 0.30] },
    surfaces: [
      { label: '键盘接触面', axis: 1, plane: 0.765, span: [-0.24, 0.18, 0.24, 0.30] },
      { label: '屏幕正面', axis: 2, plane: -0.13, span: [-0.24, 0.88, 0.24, 1.18] },
    ],
    empty: [{ label: '键盘上方手部空间', box: [-0.28, 0.80, 0.13, 0.28, 1.00, 0.37] }],
  },
  // All owner drawings use these same envelopes; surfaces recolour structural voxels only.
  door: { label: '藏墙推拉房门', envelope: [-0.70, 0, -0.10, 0.70, 2.28, 0.05], variants: { slider: [-0.36, 0, -0.10, 0.36, 2.28, 0.10] }, surfaces: [], empty: [] },
  floor: { label: '地板', envelope: [0, -0.08, 0, 4, 0, 6], surfaces: [], empty: [] },
  wall: { label: '内墙', envelope: [0, 0, 0, 6, 3, 0.034], surfaces: [], empty: [] },
  baseboard: { label: '墙脚', envelope: [0, 0, 0, 6, 0.9, 0.034], surfaces: [], empty: [] },
  chair: {
    // Same 0.46 x 0.46 m seat and 0.88 m back as CHAIR2; back is at +z here.
    label: '椅子', footprint: [-0.23, -0.23, 0.23, 0.23], collision: [-0.27, -0.30, 0.84, 0.30],
    envelope: [-0.23, 0, -0.23, 0.23, 0.88, 0.23], top: 0.43,
    seat: [0, 0.43, 0.06], stand: [0.54, 0, 0], yaw: 0,
    surfaces: [{ label: '座面', axis: 1, plane: 0.43, span: [-0.18, -0.16, 0.18, 0.16] }],
    empty: [
      { label: '坐下后身体空间', box: [-0.20, 0.46, -0.22, 0.20, 1.70, 0.14] },
      // A side exit avoids both the desk in front (-z) and the backrest (+z).
      { label: '侧向离座经过空间', box: [-0.20, 0.50, -0.20, 0.84, 1.70, 0.14] },
      { label: '侧向站立空间', box: [0.24, 0, -0.30, 0.84, 1.70, 0.30] },
    ],
  },
  bed: {
    // Existing BED: long axis x, head at +x. Small envelope padding contains coarse voxels.
    // Default access is -z; +z is an explicit alternative, never a second required exit.
    accessSide: '-z',
    label: '床', footprint: [-1, -0.60, 1, 0.60], collision: [-1.02, -1.25, 1.02, 0.62],
    envelope: [-1.02, -0.02, -0.62, 1.02, 0.95, 0.62], top: 0.50,
    seat: [0.05, 0.50, -0.43], stand: [0.05, 0, -0.95], yaw: 0,
    lie: { seatY: 0.50, flat: true, hip: [0.05, 0.50, 0], headPoint: [0.70, 0.50, 0],
      exits: [[0.05, 0, -0.95]] },
    surfaces: [{ label: '床面', axis: 1, plane: 0.50, span: [-0.88, -0.54, 0.44, 0.54] }],
    empty: [
      { label: '躺姿身体空间', box: [-0.88, 0.54, -0.28, 0.46, 1.05, 0.28] },
      { label: '枕头上方头部空间', box: [0.50, 0.64, -0.28, 0.84, 1.05, 0.28] },
      { label: '床侧坐起空间', box: [-0.25, 0.54, -0.62, 0.35, 1.70, -0.28] },
      { label: '床侧起身空间一', box: [-0.25, 0, -1.25, 0.35, 1.70, -0.65] },
    ],
  },
  lamp: {
    // Existing NIGHTSTAND: cabinet plus lamp, not a new free-standing smaller lamp.
    label: '床头柜台灯', footprint: [-0.225, -0.20, 0.225, 0.20], collision: [-0.30, -0.22, 0.30, 0.85],
    envelope: [-0.245, -0.02, -0.22, 0.245, 0.86, 0.245], top: 0.55,
    stand: [0, 0, 0.55], yaw: 0,
    light: { position: [-0.075, 0.78, -0.05], color: [1, 0.72, 0.4], radius: 2.6, power: 0.85 },
    surfaces: [{ label: '灯柜前侧台面', axis: 1, plane: 0.55, span: [-0.16, 0.08, 0.16, 0.16] }],
    empty: [{ label: '开关灯站立空间', box: [-0.30, 0, 0.25, 0.30, 1.70, 0.85] }],
  },
});
// Decor except the cushion is visual only. A cushion uses the same framework seat contract as a chair.
// flat/wall pieces do not block walking; the others block their footprint like any furniture.
const decor = (label, [x, z, h], extra = {}) => ({ label, footprint: [-x, -z, x, z], collision: [-x, -z, x, z],
  envelope: [-x, 0, -z, x, h, z], surfaces: [], empty: [], ...extra });
export const DECOR_SPEC = freeze({
  rug: decor('织毯', [0.8, 0.6, 0.02], { flat: true }),
  shelf: decor('矮书架', [0.5, 0.15, 0.9]),
  plant: decor('绿植', [0.25, 0.25, 1.6]),
  scroll: decor('挂轴', [0.25, 0.04, 2.1], { wall: true }),
  cushion: decor('坐垫', [0.27, 0.27, 0.12], {
    flat: true,
    top: 0.12, seat: [0, 0.12, 0], stands: [[-0.60, 0, 0], [0.60, 0, 0], [0, 0, 0.60]], yaw: 0, motion: '坐垫正坐',
    // Flat when unused; seating checks the current body and one available exit at use time.
    surfaces: [{ label: '坐垫支撑面', axis: 1, plane: 0.12, span: [-0.18, -0.18, 0.18, 0.18] }],
  }),
  lowtable: decor('小几', [0.4, 0.2, 0.45]),
});
// Reflect only access-related fields. Head/hip and the bed geometry keep their axes.
const mirrorPointZ = ([x, y, z]) => [x, y, -z];
const mirrorBoxZ = ([x0, y0, z0, x1, y1, z1]) => [x0, y0, -z1, x1, y1, -z0];
const oppositeBed = freeze({ ...FURNITURE_SPEC.bed, accessSide: '+z',
  collision: [-1.02, -0.62, 1.02, 1.25],
  seat: mirrorPointZ(FURNITURE_SPEC.bed.seat), stand: mirrorPointZ(FURNITURE_SPEC.bed.stand), yaw: Math.PI,
  lie: { ...FURNITURE_SPEC.bed.lie, exits: FURNITURE_SPEC.bed.lie.exits.map(mirrorPointZ) },
  empty: FURNITURE_SPEC.bed.empty.map(zone => zone.label.startsWith('床侧') ? { ...zone, box: mirrorBoxZ(zone.box) } : zone),
});
export function furnitureKind(kind, { bedAccessSide = '-z', width, depth, variant } = {}) {
  if (Object.hasOwn(DECOR_SPEC, kind)) return DECOR_SPEC[kind];
  if (!['desk', 'computer', 'chair', 'bed', 'lamp', 'door', 'floor', 'wall', 'baseboard'].includes(kind)) throw Error('未知家具规格：' + kind);
  if (!['-z', '+z'].includes(bedAccessSide)) throw Error('床上下侧必须是 -z 或 +z');
  let base = kind === 'bed' && bedAccessSide === '+z' ? oppositeBed : FURNITURE_SPEC[kind];
  if (kind === 'door' && variant === 'slider') base = freeze({ ...base, envelope: base.variants.slider });
  if (['floor', 'wall', 'baseboard'].includes(kind) && width !== undefined) {
    const envelope = [...base.envelope];
    if (!Number.isFinite(width) || width <= 0 || width > base.envelope[3] + 1e-9 ||
      (depth !== undefined && (!Number.isFinite(depth) || depth <= 0 || depth > base.envelope[5] + 1e-9))) throw Error('房间表面尺寸超出规格');
    envelope[3] = width; if (depth !== undefined) envelope[5] = depth;
    return freeze({ ...base, envelope });
  }
  return base;
}
// Desk/chair facing only: room rot=0 faces +z; contract rotation=0 faces -z.
// Bed/lamp recipes retain their original axes and must NOT use this half-turn.
// Convert the room's degree-valued facing, not an already converted pose/saved Group rotation.
export function roomFurnitureRotation(rot = 0) {
  if (!Number.isFinite(rot)) throw Error('房间家具朝向无效');
  return rot * Math.PI / 180 + Math.PI;
}
// Rotation is in radians, with the same handedness as three.js rotation.y.
export function furniturePose(at = {}) {
  const x = at.x ?? 0, y = at.y ?? 0, z = at.z ?? 0, rotation = at.rotation ?? 0;
  if (![x, y, z, rotation].every(Number.isFinite)) throw Error('家具位置或朝向无效');
  const c = Math.cos(rotation), s = Math.sin(rotation);
  return { x, y, z, rotation,
    point: ([a, b, d]) => [x + c * a + s * d, y + b, z - s * a + c * d],
    direction: ([a, b, d]) => [c * a + s * d, b, -s * a + c * d],
  };
}
export function furnitureInteraction(kind, at = {}, { id, screenId = null, metersPerUnit = 1, bedAccessSide = '-z' } = {}) {
  const spec = furnitureKind(kind, { bedAccessSide }), p = furniturePose(at);
  if (typeof id !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(id)) throw Error('家具需要固定编号');
  if (!Number.isFinite(metersPerUnit) || metersPerUnit <= 0) throw Error('家具单位比例无效');
  if (screenId !== null && (typeof screenId !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(screenId))) throw Error('屏幕需要固定编号');
  const point = v => p.point(v).map(n => n / metersPerUnit);
  const result = { id, version: FURNITURE_SPEC.version, draft: true, units: metersPerUnit === 1 ? 'metres' : 'yard',
    // A desk owns its seat; no chair reference or style-supplied point enters this function.
    ownerId: id, screenId, yaw: (spec.yaw ?? 0) + p.rotation };
  if (spec.accessSide) result.bedAccessSide = spec.accessSide;
  if (spec.motion) result.motion = spec.motion;
  if (spec.stand || spec.stands) result.stand = point(spec.stand || spec.stands[0]);
  if (spec.stands) result.stands = spec.stands.map(point);
  if (spec.seat) Object.assign(result, { sit: point(spec.seat), seatHeight: spec.seat[1] / metersPerUnit });
  if (spec.lie) result.lie = { seatY: spec.lie.seatY / metersPerUnit, flat: spec.lie.flat,
    hip: point(spec.lie.hip), headPoint: point(spec.lie.headPoint), exits: spec.lie.exits.map(point) };
  if (spec.light) result.light = { position: point(spec.light.position), color: [...spec.light.color],
    radius: spec.light.radius / metersPerUnit, power: spec.light.power };
  if (spec.hands) result.hands = Object.fromEntries(Object.entries(spec.hands).map(([k, v]) => [k, point(v)]));
  if (spec.screen) result.screen = { position: point(spec.screen.position), normal: p.direction(spec.screen.normal) };
  return freeze(result);
}
