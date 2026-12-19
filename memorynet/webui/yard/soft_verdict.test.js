// The user's 10% soft-part line on synthetic series: each rule must be able to fail on its own.
import { makeSoftVerdict, judgedForDepth, SOFT_VERDICT } from './soft_verdict.js';

export function runSoftVerdictTests() {
  let checks = 0;
  const check = (ok, why) => { checks++; if (!ok) throw Error(why); };
  const dt = 1 / 60, hit = { part: 'skirt', furniture: 'chair', depth: 0.05, toleranceMetres: 0.02 };
  const run = ({ deepIn = {}, frames = { 坐下: 100, 起身: 100 }, path = () => [0, 0, 0], hold = t => [0, 0, 0] } = {}) => {
    const v = makeSoftVerdict();
    let f = 0;
    for (const [phase, n] of Object.entries(frames)) for (let i = 0; i < n; i++, f++)
      v.frame(phase, f, f ? dt : 0, [['skirt', path(f)]], i < (deepIn[phase] || 0) ? [hit] : []);
    const total = Math.round(SOFT_VERDICT.settleSeconds * 60), from = total - Math.round(SOFT_VERDICT.jitterWindowSeconds * 60);
    for (let k = 1; k <= total; k++) v.settle(k, dt, [['skirt', hold(k)]], k > from);
    return v.result();
  };
  check(run().ok, 'still, untouched cloth passes');
  check(run({ deepIn: { 坐下: 10 } }).ok, 'deep for exactly 10% of a motion passes');
  const over = run({ deepIn: { 坐下: 11 } });
  check(!over.ok && !over.phases.坐下.ok && over.phases.起身.ok, '11% in one motion fails that motion');
  check(!run({ deepIn: { 坐下: 11 }, frames: { 坐下: 100, 打字: 1000 } }).ok, 'a long clean motion cannot dilute a short one');
  check(over.phases.坐下.worst.furniture === 'chair', 'the worst deep contact is named');
  const flung = run({ path: f => [f === 50 ? 0.1 : 0, 0, 0] });
  check(!flung.ok && flung.broken.some(b => b.reason === '一帧甩出'), 'a 10 cm jump in one frame is flung');
  check(run({ path: f => [f * 0.01, 0, 0], hold: () => [1.99, 0, 0] }).ok, 'carried along at 0.6 m/s is not flung');
  check(run({ path: f => [0.0005 * f * f, 0, 0], hold: () => [0.0005 * 199 * 199, 0, 0] }).ok, 'a tail tip speeding up to 6 m/s over frames is not flung');
  check(!run({ path: f => [f === 30 ? NaN : 0, 0, 0] }).ok, 'non-finite positions fail');
  const shake = run({ hold: k => [k % 2 ? 0.002 : 0, 0, 0] });
  check(!shake.ok && shake.jitter.length === 1, 'shaking at the end of the hold fails');
  check(run({ hold: k => [0.03 * Math.sin(2 * Math.PI * k / 60), 0, 0] }).ok, 'a slow 1 Hz sway is not shaking');
  check(run({ hold: k => [k < 40 ? (k % 2 ? 0.002 : 0) : 0, 0, 0] }).ok, 'settling shake before the judged window is allowed');
  check(run({ hold: k => [k % 2 ? 0.0005 : 0, 0, 0] }).ok, 'sub-millimetre flicker is below the shaking line');
  const wing = { bone: { name: 'Claude_Wing_L_1', parent: null } }, hair = { bone: { name: 'Back_Hair_1', parent: null } };
  check(!judgedForDepth({ bone: { name: 'Feather', parent: wing.bone } }) && judgedForDepth(hair), 'wings are excluded from the depth line, hair is not');
  return checks;
}
