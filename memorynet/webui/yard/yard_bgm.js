// Yard background music (user, 2026-11-07: "先接入院子吧 之后再慢慢修改").
// Same engine as bgm.html (the audition page), synthesized live with Web Audio: no audio files, no downloads.
// Noon and dusk play the warm set (A), night plays the open set (B); a piece, then a long quiet, then another.
// bgm.html stays standalone so it opens by double-click; keep the two engines in step when tuning.

function mulberry32(a) { return function () { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
const mtof = m => 440 * Math.pow(2, (m - 69) / 12);
const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
const MAJOR = [0, 2, 4, 5, 7, 9, 11], MINOR = [0, 2, 3, 5, 7, 8, 10];
const PENTA_MAJ = [0, 2, 4, 7, 9], PENTA_MIN = [0, 3, 5, 7, 10];
const stepOf = (scale, i) => scale[((i % scale.length) + scale.length) % scale.length] + 12 * Math.floor(i / scale.length);
const chordOf = (scale, deg) => [0, 2, 4].map(k => stepOf(scale, deg - 1 + k));

export const VERSIONS = {
  A: { label: '温暖', irSec: 2.4, pad: false, defaults: { tempo: 1, density: 1, bright: 0.55, reverb: 0.3 }, pieces: [
    { name: '午后', seed: 11, root: 60, mode: 'major', bpm: 72, meter: 4, sec: 48, prog: [1, 5, 6, 4] },
    { name: '窗边', seed: 23, root: 65, mode: 'major', bpm: 84, meter: 3, sec: 44, prog: [1, 4, 1, 5] },
    { name: '小雨', seed: 37, root: 62, mode: 'minor', bpm: 64, meter: 4, sec: 50, prog: [1, 6, 3, 7] },
    { name: '回家', seed: 41, root: 67, mode: 'major', bpm: 78, meter: 4, sec: 46, prog: [4, 1, 5, 6] } ] },
  B: { label: '空旷', irSec: 5, pad: true, defaults: { tempo: 1, density: 1, bright: 0.4, reverb: 0.5 }, pieces: [
    { name: '原野', seed: 101, root: 64, mode: 'minor', bpm: 56, meter: 4, sec: 50, prog: [1, 6, 4, 1] },
    { name: '晚风', seed: 113, root: 57, mode: 'major', bpm: 52, meter: 4, sec: 50, prog: [1, 4, 6, 5] },
    { name: '星夜', seed: 127, root: 61, mode: 'minor', bpm: 48, meter: 3, sec: 50, prog: [1, 7, 6, 7] },
    { name: '远方', seed: 131, root: 58, mode: 'major', bpm: 60, meter: 4, sec: 48, prog: [1, 2, 4, 1] } ] },
};
// Which set goes with which of the yard's times; anything unknown falls back to the warm set.
export const VERSION_FOR_TIME = { noon: 'A', dusk: 'A', night: 'B' };

function makeMotif(R, beats, hi, sparse) {
  const out = []; let i = 2 + Math.floor(R() * (hi - 3));
  for (let s = 0; s < beats * 2; s++) {
    let p = s === 0 ? 0.85 : s % 2 === 0 ? 0.5 : 0.2; if (sparse) p *= 0.6;
    const r = R(), step = [-2, -1, -1, 0, 1, 1, 2, 3, -3][Math.floor(R() * 9)];
    i = clamp(i + step, 0, hi);
    out.push({ off: s / 2, i, vel: 0.36 + R() * 0.2, dur: [1, 1.5, 2, 3][Math.floor(R() * 4)], r, p });
  }
  return out;
}
export function compose(p, ver) {
  const R = mulberry32(p.seed), sparse = ver.pad, bar = p.meter, per = 2;
  const scale = p.mode === 'minor' ? MINOR : MAJOR, pent = p.mode === 'minor' ? PENTA_MIN : PENTA_MAJ;
  let bars = Math.round(p.sec * p.bpm / 60 / bar) - 2; bars = Math.max(8, bars - bars % per);
  const hi = p.root >= 64 ? 8 : 10, ev = [];
  for (let b = 0; b < bars; b += per) {
    const last = b + per >= bars, chord = chordOf(scale, last ? 1 : p.prog[(b / per) % p.prog.length]);
    const t0 = b * bar, len = per * bar, low = p.root - 24 + chord[0] < 33 ? p.root - 12 : p.root - 24;
    if (sparse) {
      ev.push({ beat: t0, kind: 'pad', midis: chord.map(c => p.root - 12 + c), vel: 0.16, dur: len, r: 0, p: 1 });
      ev.push({ beat: t0, kind: 'bass', midi: low + chord[0], vel: 0.32, dur: len, r: 0, p: 1 });
      if (R() < 0.5) ev.push({ beat: t0 + Math.floor(R() * len), kind: 'piano', midi: p.root + 12 + stepOf(pent, Math.floor(R() * 5)), vel: 0.16, dur: 3, r: R(), p: 0.7 });
    } else {
      ev.push({ beat: t0, kind: 'piano', midi: low + chord[0], vel: 0.3, dur: len, r: 0, p: 1 });
      const shape = [0, 1, 2, 1];
      for (let s = 1; s < len * 2; s++) ev.push({ beat: t0 + s / 2, kind: 'piano', midi: p.root - 12 + chord[shape[Math.floor(s / 2) % 4]], vel: 0.2, dur: 1.5, r: R(), p: s % 2 === 0 ? 0.36 : 0.12 });
    }
  }
  const motifs = [];
  for (let b = sparse ? 2 : 1; b < bars - 1;) {
    const plen = Math.min(bars - 1 - b, R() < 0.6 ? 2 : R() < 0.5 ? 1 : 3);
    let motif;
    if (motifs.length && R() < 0.45) { const m = motifs[Math.floor(R() * motifs.length)], sh = [0, 0, 1, -1, 2][Math.floor(R() * 5)]; motif = m.filter(n => n.off < plen * bar).map(n => ({ ...n, i: clamp(n.i + sh, 0, hi) })); }
    else { motif = makeMotif(R, plen * bar, hi, sparse); motifs.push(motif); }
    for (const n of motif) ev.push({ beat: b * bar + n.off, kind: 'piano', midi: p.root + stepOf(pent, n.i), vel: n.vel, dur: n.dur, r: n.r, p: n.p });
    b += plen + (sparse ? 2 + Math.floor(R() * 3) : 1 + Math.floor(R() * 2));
  }
  const tonic = chordOf(scale, 1), end = (bars - 1) * bar;
  [p.root - 12, p.root - 12 + tonic[2], p.root + tonic[1], p.root + 12].forEach((m, k) => ev.push({ beat: end + k * 0.35, kind: 'piano', midi: m, vel: 0.3, dur: bar * 2, r: 0, p: 1 }));
  ev.sort((a, b) => a.beat - b.beat);
  return { events: ev, totalBeats: (bars + 2) * bar };
}

const noiseBufs = new WeakMap();
function noise(c) { let b = noiseBufs.get(c); if (!b) { b = c.createBuffer(1, c.sampleRate * 0.1, c.sampleRate); const d = b.getChannelData(0), R = mulberry32(3); for (let i = 0; i < d.length; i++) d[i] = R() * 2 - 1; noiseBufs.set(c, b); } return b; }
function piano(c, dest, t, midi, vel, dur) {
  const f = mtof(midi), ring = clamp(3.6 - (midi - 60) * 0.06, 1.2, 5), off = t + Math.min(dur, ring * 1.3);
  const out = c.createGain(); out.gain.setValueAtTime(vel * 0.5, t); out.gain.setTargetAtTime(0, off, 0.25); out.connect(dest);
  [1, 0.45, 0.22, 0.1, 0.05].forEach((amp, k) => {
    const fk = f * (k + 1) * Math.sqrt(1 + 0.0004 * (k + 1) * (k + 1)); if (fk > 16000) return;
    const o = c.createOscillator(), g = c.createGain(); o.frequency.value = fk;
    g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(amp * (k ? 0.6 + vel * 0.8 : 1), t + 0.004 + k * 0.001); g.gain.setTargetAtTime(0, t + 0.012, ring / (1 + k * 0.9) / 3);
    o.connect(g); g.connect(out); o.start(t); o.stop(off + 1.5);
  });
  const n = c.createBufferSource(), bp = c.createBiquadFilter(), ng = c.createGain(); n.buffer = noise(c);
  bp.type = 'bandpass'; bp.frequency.value = Math.min(8000, f * 3); bp.Q.value = 1.5;
  ng.gain.setValueAtTime(vel * 0.08, t); ng.gain.exponentialRampToValueAtTime(0.0001, t + 0.03);
  n.connect(bp); bp.connect(ng); ng.connect(out); n.start(t); n.stop(t + 0.05);
}
function pad(c, dest, t, midis, vel, dur) {
  const out = c.createGain(), lp = c.createBiquadFilter(); lp.type = 'lowpass'; lp.frequency.value = 900; lp.Q.value = 0.3;
  out.gain.setValueAtTime(0, t); out.gain.linearRampToValueAtTime(vel, t + Math.min(3, dur * 0.4)); out.gain.setValueAtTime(vel, t + dur); out.gain.linearRampToValueAtTime(0, t + dur + 3);
  lp.connect(out); out.connect(dest);
  for (const m of midis) for (const d of [-7, 7]) { const o = c.createOscillator(), g = c.createGain(); o.type = 'triangle'; o.frequency.value = mtof(m); o.detune.value = d; g.gain.value = 0.5 / midis.length; o.connect(g); g.connect(lp); o.start(t); o.stop(t + dur + 3.2); }
}
function bass(c, dest, t, midi, vel, dur) {
  const g = c.createGain(); g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(vel, t + 0.08); g.gain.setTargetAtTime(vel * 0.4, t + 0.1, dur * 0.3); g.gain.setTargetAtTime(0, t + dur, 0.6); g.connect(dest);
  [[1, 1], [2, 0.3]].forEach(([h, a]) => { const o = c.createOscillator(), og = c.createGain(); o.frequency.value = mtof(midi) * h; og.gain.value = a; o.connect(og); og.connect(g); o.start(t); o.stop(t + dur + 4); });
}
function playEvent(c, dest, e, t, spb) {
  if (e.kind === 'piano') piano(c, dest, t, e.midi, e.vel, e.dur * spb);
  else if (e.kind === 'pad') pad(c, dest, t, e.midis, e.vel, e.dur * spb);
  else bass(c, dest, t, e.midi, e.vel, e.dur * spb);
}
function makeIR(c, sec) {
  const n = Math.floor(c.sampleRate * sec), b = c.createBuffer(2, n, c.sampleRate), fade = c.sampleRate * 0.01;
  for (let ch = 0; ch < 2; ch++) { const d = b.getChannelData(ch), R = mulberry32(7 + ch); let y = 0;
    for (let i = 0; i < n; i++) { const t = i / n; y += ((R() * 2 - 1) - y) * (0.6 - 0.5 * t); d[i] = y * Math.pow(1 - t, 2.2) * Math.min(1, i / fade); } }
  return b;
}
const brightHz = b => 800 * Math.pow(2, b * 3.5);
// Per-version chain: input -> dry + reverb -> lowpass -> compressor -> out (into the shared master gain).
function buildGraph(c, ver, dest) {
  const s = ver.defaults, g = { input: c.createGain(), dry: c.createGain(), wet: c.createGain(), conv: c.createConvolver(), tone: c.createBiquadFilter(), comp: c.createDynamicsCompressor() };
  g.conv.buffer = makeIR(c, ver.irSec); g.tone.type = 'lowpass'; g.tone.Q.value = 0.5; g.tone.frequency.value = brightHz(s.bright);
  g.comp.threshold.value = -14; g.comp.ratio.value = 4; g.comp.attack.value = 0.01; g.comp.release.value = 0.3;
  g.wet.gain.value = s.reverb * 1.2; g.dry.gain.value = 1 - s.reverb * 0.5;
  g.input.connect(g.dry); g.input.connect(g.conv); g.conv.connect(g.wet);
  g.dry.connect(g.tone); g.wet.connect(g.tone); g.tone.connect(g.comp); g.comp.connect(dest);
  return g;
}

// The player. Opens no audio until the first click or key in the page (browsers require it), then plays
// a piece, waits gapSec, plays another; on/off and volume are kept in this browser's storage.
// timeOf() returns the yard's current time key; the set is chosen when each piece starts, so a time change
// lets the playing piece finish and the next one comes from the new set.
export function makeBgm({ timeOf = () => 'dusk', gapSec = [25, 90], seed = Date.now() } = {}) {
  const KEY = 'yard-bgm';
  let saved = {}; try { saved = JSON.parse(localStorage.getItem(KEY) || '{}') || {}; } catch {}
  const st = { on: saved.on !== false, volume: clamp(Number.isFinite(saved.volume) ? saved.volume : 0.18, 0, 0.5) };
  const R = mulberry32(seed >>> 0), listeners = new Set(), lastIdx = { A: -1, B: -1 };
  let ctx = null, master = null, graphs = {}, run = null, nextAt = 0, timer = 0, hiddenPause = false;
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify({ on: st.on, volume: st.volume })); } catch {} };
  const notify = () => { const s = status(); for (const f of listeners) f(s); };
  function status() {
    const now = ctx ? ctx.currentTime : 0;
    return { on: st.on, volume: st.volume, started: !!ctx, playing: run ? { set: run.set, name: run.p.name } : null,
      quietSec: !run && ctx && st.on ? Math.max(0, Math.round(nextAt - now)) : 0 };
  }
  function ensure() {
    if (!ctx) {
      ctx = new AudioContext(); master = ctx.createGain(); master.gain.value = st.on ? st.volume : 0; master.connect(ctx.destination);
      nextAt = ctx.currentTime + 1.5; timer = setInterval(tick, 50);
    }
    if (ctx.state === 'suspended' && !document.hidden) ctx.resume();
  }
  function pick(set) {
    const n = VERSIONS[set].pieces.length; let i = Math.floor(R() * n);
    if (i === lastIdx[set] && n > 1) i = (i + 1) % n;
    return lastIdx[set] = i;
  }
  function start() {
    const set = VERSIONS[VERSION_FOR_TIME[timeOf()]] ? VERSION_FOR_TIME[timeOf()] : 'A', ver = VERSIONS[set];
    const p = ver.pieces[pick(set)], g = graphs[set] || (graphs[set] = buildGraph(ctx, ver, master));
    const bus = ctx.createGain(); bus.connect(g.input);
    run = { set, p, comp: compose(p, ver), bus, i: 0, t0: ctx.currentTime + 0.15, spb: 60 / (p.bpm * ver.defaults.tempo), density: ver.defaults.density };
    notify();
  }
  function fadeOut() {
    if (!run) return; const bus = run.bus; run = null;
    bus.gain.setTargetAtTime(0, ctx.currentTime, 0.4); setTimeout(() => bus.disconnect(), 3000);
  }
  function tick() {
    if (ctx.state !== 'running' || !st.on) return;
    const now = ctx.currentTime;
    if (!run) { if (now >= nextAt) start(); return; }
    const ev = run.comp.events;
    while (run.i < ev.length && run.t0 + ev[run.i].beat * run.spb < now + 0.3) {
      const e = ev[run.i++]; if (e.r < e.p * run.density) playEvent(ctx, run.bus, e, Math.max(run.t0 + e.beat * run.spb, now + 0.01), run.spb);
    }
    if (run.t0 + run.comp.totalBeats * run.spb < now) {
      run = null; nextAt = now + gapSec[0] + R() * (gapSec[1] - gapSec[0]); notify();
    }
  }
  const wake = () => { if (st.on) ensure(); };
  addEventListener('pointerdown', wake, true); addEventListener('keydown', wake, true);
  document.addEventListener('visibilitychange', () => {
    if (!ctx) return;
    if (document.hidden && ctx.state === 'running') { ctx.suspend(); hiddenPause = true; }
    else if (!document.hidden && hiddenPause) { ctx.resume(); hiddenPause = false; }
  });
  return {
    get status() { return status(); },
    onChange(f) { listeners.add(f); f(status()); return () => listeners.delete(f); },
    setOn(on) {
      st.on = !!on; save();
      if (ctx) {
        master.gain.setTargetAtTime(st.on ? st.volume : 0, ctx.currentTime, 0.2);
        if (!st.on) fadeOut(); else { ensure(); nextAt = ctx.currentTime + 1; }
      } else if (st.on) ensure();
      notify();
    },
    setVolume(v) {
      st.volume = clamp(+v || 0, 0, 0.5); save();
      if (ctx && st.on) master.gain.setTargetAtTime(st.volume, ctx.currentTime, 0.08);
      notify();
    },
    // Start the next piece now instead of waiting out the quiet.
    next() { if (!st.on) return; ensure(); fadeOut(); nextAt = ctx.currentTime + 0.6; notify(); },
  };
}
