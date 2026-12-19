// The user's soft-part line (11-17, chapter 409): brushing a centimetre or two into furniture is fine;
// deep penetration may last at most 10% of each motion's own time (never averaged across motions);
// a broken/flung soft part, or one still jittering after the body has stopped, fails at once.
// Plain numbers only, so the same verdict serves the rehearsal, the fitting page and tests.
export const SOFT_VERDICT = {
  deepShare: 0.10,
  flingMetresPerSecond: 3,    // 5 cm in one 60 fps frame...
  flingJump: 4,               // ...and four times the frame before: a long tail whipping speeds up over frames, a snap doesn't
  settleSeconds: 1.5,         // held still after the last motion ends
  jitterWindowSeconds: 0.5,   // only the end of the hold is judged; springs may still be settling before it
  jitterMetresPerSecond: 0.06, // 1 mm per 60 fps frame
  jitterShare: 0.25,          // one part reversing this often is shaking; a slow sway reverses a few times a second
};
// Wings take no furniture collision by the user's decision; they are reported, not judged.
export const judgedForDepth = part => { for (let b = part.bone; b; b = b.parent) if (/wing/i.test(b.name)) return false; return true; };

export function makeSoftVerdict(rules = SOFT_VERDICT) {
  const phases = new Map(), last = new Map(), broken = [];
  let settleFrames = 0;
  const jitter = new Map();
  // points: Map(part name -> [x, y, z] metres); deep: hits deeper than their part's tolerance this frame.
  function move(name, p, dt, phase, frame, settling) {
    if (!p.every(Number.isFinite)) { broken.push({ phase, frame, part: name, reason: '位置不是有限数' }); return; }
    const before = last.get(name), d = before && dt ? p.map((n, i) => n - before.p[i]) : null, speed = d ? Math.hypot(...d) / dt : 0;
    last.set(name, { p, d, speed });
    if (!d) return;
    if (speed > rules.flingMetresPerSecond && speed > rules.flingJump * (before.speed || 0))
      broken.push({ phase, frame, part: name, reason: '一帧甩出', metresPerSecond: speed });
    if (settling && before.d && speed > rules.jitterMetresPerSecond && d[0] * before.d[0] + d[1] * before.d[1] + d[2] * before.d[2] < 0)
      jitter.set(name, (jitter.get(name) || 0) + 1);
  }
  return {
    frame(phase, frame, dt, points, deep) {
      const row = phases.get(phase) || { frames: 0, deepFrames: 0, worst: null };
      phases.set(phase, row); row.frames++;
      if (deep.length) {
        row.deepFrames++;
        for (const h of deep) if (!row.worst || h.depth - h.toleranceMetres > row.worst.depth - row.worst.toleranceMetres) row.worst = h;
      }
      for (const [name, p] of points) move(name, p, dt, phase, frame, false);
    },
    // The hold after stopping; only its last jitterWindowSeconds count toward jitter.
    settle(frame, dt, points, judged) {
      settleFrames += judged ? 1 : 0;
      for (const [name, p] of points) move(name, p, dt, '停下', frame, judged);
    },
    result() {
      const byPhase = Object.fromEntries([...phases].map(([phase, r]) => [phase,
        { ...r, share: r.frames ? r.deepFrames / r.frames : 0, ok: r.deepFrames <= rules.deepShare * r.frames + 1e-9 }]));
      const shaking = [...jitter].filter(([, n]) => settleFrames && n > rules.jitterShare * settleFrames)
        .map(([part, reversals]) => ({ part, reversals, frames: settleFrames }));
      const deepOk = Object.values(byPhase).every(r => r.ok);
      return { ok: deepOk && !broken.length && !shaking.length && settleFrames > 0, deepOk, phases: byPhase,
        broken: broken.slice(0, 20), brokenCount: broken.length, jitter: shaking, settleFrames, rules,
        unmeasured: '只量 CPU 方块；显卡推开后的网格是否看得见、是否被拉裂，仍要在真窗口看' };
    },
  };
}
