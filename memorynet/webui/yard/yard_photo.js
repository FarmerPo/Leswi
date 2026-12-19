// The yard's camera (2026-11-14, user: "大家过来拍照了"). A 拍照 button: 3, 2, 1 -- the members in the yard are told
// once, as the count starts, that a photo is about to be taken; what they do about it is theirs -- then the shutter,
// the picture held still on the screen, and hung in the frame on the common corner's wall. The canvas is recorded from
// the count's start and stopped on the shutter's frame. Saved in Leswi as the chat is (plain), and hung again when the
// home opens. Where they go, how they stand, their faces: theirs, not this file's.
//
// Leswi's side (web_yard.py, yard_layout.py save_photo / photos / hang_photo, Codex's):
//   GET  /api/yard/photos       -> {photos: [{id, taken, frame: frame id | null, image: url, video: url | null}]}
//   POST /api/yard/photos       {image: 'data:image/png;base64,..', video: 'data:video/webm;base64,..' | null, frame?}
//                               -> one photo, as in the list
//   POST /api/yard/photos/hang  {id, frame: frame id | null} -> {photos: [...]}  (a frame holds one photo)
//   POST /api/yard/happened     {kind: 'camera', what: 'countdown', seconds: 3, place: [x, z], perceivers}  (by tell,
//                               dyn.html tellLeswi, which adds who saw / heard it; no text: not anyone's words)
// A frame id is yard_world.js photoFrames'. The image and video urls are fetched as given (with the home's token).
// A page opened on its own (no Leswi) still takes and hangs the photo, for as long as the page is open.

const COUNT = 3, HOLD_MS = 2600, FLASH_MS = 350;
const TEXTURE_W = 1040;   // (the frame's picture; its height follows the frame's own proportions)

// (11-14, user: no button on the screen -- P takes the photo, from yard_input.js; Esc in the count calls it off, Esc on
// the picture only puts the picture away: the photo is still saved and hung.)
export function makeYardPhoto({ THREE, renderer, scene, camera, frames, apiUrl = () => null, tell = () => {}, tickMs = 1000, say: tellUser = null }) {
  const hung = new Map();   // frame id -> { mesh, photo }
  const status = { busy: false, last: null, error: null };
  const canvas = renderer.domElement;
  let phase = null, cancelled = false, stillShown = false, wake = null;   // phase: 'countdown' | 'preview' | null

  // ---- what is on the screen: the count, the flash and the still (the button stays in the page, not on the screen)
  const button = document.createElement('button'); button.id = 'yard-photo-btn'; button.type = 'button'; button.textContent = '拍照';
  button.title = '倒数 3、2、1 后拍下这一刻，照片挂到公共角的墙上'; button.hidden = true;
  const count = document.createElement('div'); count.id = 'yard-photo-count';
  count.style.cssText = 'position:fixed;inset:0;display:none;align-items:center;justify-content:center;z-index:12;pointer-events:none;'
    + 'color:#fff;font:bold 140px "Microsoft YaHei",sans-serif;text-shadow:0 4px 18px #000a';
  const still = document.createElement('canvas'); still.id = 'yard-photo-still';
  still.style.cssText = 'position:fixed;left:0;top:0;width:100vw;height:100vh;display:none;z-index:12;pointer-events:none;transition:opacity .5s';
  const flash = document.createElement('div');
  flash.style.cssText = `position:fixed;inset:0;background:#fff;opacity:0;z-index:13;pointer-events:none;transition:opacity ${FLASH_MS}ms`;
  // (a page with the yard's hints gives its own line to say things with; on its own, a line of the same look here)
  const note = document.createElement('div'); note.id = 'yard-photo-note'; note.className = 'yard-tip yard-toast';
  note.style.cssText = 'z-index:14';
  document.body.append(button, count, still, flash, note);
  button.onclick = () => take();
  let noteTimer = 0;
  const say = (text, ms = 5000) => {
    if (tellUser) { tellUser(text); return; }
    note.textContent = text; note.classList.add('show'); clearTimeout(noteTimer); noteTimer = setTimeout(() => note.classList.remove('show'), ms);
  };

  // ---- sounds: a short beep for each number, the shutter's two clicks (made here; no sound files)
  let audio = null;
  const ear = () => { const A = window.AudioContext || window.webkitAudioContext; if (!A) return null; if (!audio) audio = new A(); if (audio.state === 'suspended') audio.resume(); return audio; };
  function beep(high) {
    const a = ear(); if (!a) return;
    const o = a.createOscillator(), g = a.createGain(), t = a.currentTime;
    o.frequency.value = high ? 1320 : 880; g.gain.setValueAtTime(0.12, t); g.gain.exponentialRampToValueAtTime(0.001, t + 0.15);
    o.connect(g).connect(a.destination); o.start(t); o.stop(t + 0.16);
  }
  function shutter() {
    const a = ear(); if (!a) return;
    for (const [at, level] of [[0, 0.5], [0.07, 0.3]]) {   // (the blind opening and closing: two bursts of noise)
      const n = Math.floor(a.sampleRate * 0.04), buf = a.createBuffer(1, n, a.sampleRate), d = buf.getChannelData(0);
      for (let i = 0; i < n; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / n, 3);
      const s = a.createBufferSource(), f = a.createBiquadFilter(), g = a.createGain(), t = a.currentTime + at;
      s.buffer = buf; f.type = 'bandpass'; f.frequency.value = 2400; f.Q.value = 0.8; g.gain.value = level;
      s.connect(f).connect(g).connect(a.destination); s.start(t);
    }
  }

  // ---- the recording: the canvas from the count's start, stopped on the shutter's frame. None where the browser can't.
  function record() {
    if (!window.MediaRecorder || !canvas.captureStream) return null;
    const type = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm'].find(t => MediaRecorder.isTypeSupported(t));
    if (!type) return null;
    try {
      const rec = new MediaRecorder(canvas.captureStream(30), { mimeType: type, videoBitsPerSecond: 4e6 }), parts = [];
      rec.ondataavailable = e => { if (e.data && e.data.size) parts.push(e.data); };
      const done = new Promise(res => { rec.onstop = () => res(parts.length ? new Blob(parts, { type: 'video/webm' }) : null); rec.onerror = () => res(null); });
      rec.start(250);
      return { stop: () => { if (rec.state !== 'inactive') rec.stop(); rec.stream.getTracks().forEach(t => t.stop()); return done; } };
    } catch { return null; }
  }

  // ---- the shutter's frame: drawn now and copied in the same task (the drawing buffer is not kept past it)
  function grab() {
    renderer.render(scene, camera);
    const c = document.createElement('canvas'); c.width = canvas.width; c.height = canvas.height;
    c.getContext('2d').drawImage(canvas, 0, 0);
    return c;
  }

  // ---- hanging: the picture cut to the frame's proportions (the middle of it, as a print is), on the frame's face
  function hang(frameId, source, photo) {
    const F = frames.find(f => f.id === frameId);
    if (!F) return false;
    const w = F.x1 - F.x0, h = F.y1 - F.y0, sw = source.width, sh = source.height;
    const c = document.createElement('canvas'); c.width = TEXTURE_W; c.height = Math.round(TEXTURE_W * h / w);
    const k = Math.max(c.width / sw, c.height / sh);
    c.getContext('2d').drawImage(source, (c.width - sw * k) / 2, (c.height - sh * k) / 2, sw * k, sh * k);
    const tex = new THREE.CanvasTexture(c); tex.colorSpace = THREE.SRGBColorSpace; tex.anisotropy = 4;
    let H = hung.get(frameId);
    if (!H) {
      const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshLambertMaterial({ map: tex }));
      mesh.name = 'photo:' + frameId;
      // (just off the face, turned to where the face looks)
      mesh.position.set((F.x0 + F.x1) / 2, (F.y0 + F.y1) / 2, F.z).addScaledVector(F.normal, 0.05);
      mesh.lookAt(mesh.position.clone().add(F.normal));
      scene.add(mesh); H = { mesh }; hung.set(frameId, H);
    } else { H.mesh.material.map.dispose(); H.mesh.material.map = tex; H.mesh.material.needsUpdate = true; }
    H.photo = photo;
    return true;
  }

  // ---- Leswi's side
  async function call(path, body) {
    const url = apiUrl(path);
    if (!url) return null;
    const r = await fetch(url, body === undefined ? { cache: 'no-store' }
      : { method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (!r.ok) { let why = ''; try { why = (await r.json()).error || ''; } catch {} throw new Error(why || `Leswi 回了 ${r.status}`); }
    return r.json();
  }
  const dataUrl = blob => new Promise((res, rej) => { const f = new FileReader(); f.onload = () => res(f.result); f.onerror = () => rej(f.error); f.readAsDataURL(blob); });
  async function picture(url) {
    const r = await fetch(apiUrl(url) || url, { cache: 'no-store' });
    if (!r.ok) throw new Error(`照片读不出来（${r.status}）`);
    return createImageBitmap(await r.blob());
  }

  // The photos hung when the home was last open, hung again. A photo that can't be read leaves its frame as it was.
  async function restore() {
    let list;
    try { list = await call('/api/yard/photos'); } catch (e) { status.error = e.message; say('墙上的照片没读出来：' + e.message); return 0; }
    if (!list) return 0;
    let n = 0;
    for (const photo of list.photos || []) {
      if (!photo.frame || !frames.some(f => f.id === photo.frame)) continue;
      try { if (hang(photo.frame, await picture(photo.image), photo)) n++; } catch (e) { status.error = e.message; }
    }
    return n;
  }

  // (a wait that Esc can cut short)
  const wait = ms => new Promise(r => { const id = setTimeout(() => { wake = null; r(); }, ms); wake = () => { clearTimeout(id); wake = null; r(); }; });
  // Esc: in the count, no photo is taken (the recording is dropped); on the picture, the picture goes, the photo stays.
  function cancel() {
    if (phase === 'countdown') { cancelled = true; wake?.(); return 'countdown'; }
    if (phase === 'preview') { putAway(); wake?.(); return 'preview'; }
    return null;
  }
  function putAway() { stillShown = false; still.style.display = 'none'; if (phase === 'preview') phase = null; }
  async function take(frameId = frames[0]?.id) {
    if (status.busy) return null;
    status.busy = true; status.error = null; button.disabled = true; cancelled = false; phase = 'countdown';
    const rec = record();
    let recording = !!rec;
    try {
      // (once, as the count starts: those in the yard who see or hear it perceive the camera counting; the countdown is
      // not sent three times. 11-14, user: not as the user's words -- the software must not speak for her; no text, the
      // backend words it, the camera's place is where the beeps come from)
      try { tell({ kind: 'camera', what: 'countdown', seconds: COUNT, place: [camera.position.x, camera.position.z] }); } catch {}
      count.style.display = 'flex';
      for (let i = COUNT; i > 0 && !cancelled; i--) { count.textContent = i; beep(false); await wait(tickMs); }
      count.style.display = 'none';
      if (cancelled) { say('这张不拍了'); return null; }
      const shot = grab();
      shutter();
      flash.style.transition = 'none'; flash.style.opacity = '1';
      still.width = shot.width; still.height = shot.height; still.getContext('2d').drawImage(shot, 0, 0);
      still.style.opacity = '1'; still.style.display = 'block'; stillShown = true; phase = 'preview';
      requestAnimationFrame(() => { flash.style.transition = `opacity ${FLASH_MS}ms`; flash.style.opacity = '0'; });
      recording = false;
      const [video, png] = await Promise.all([rec ? rec.stop() : null, new Promise(r => shot.toBlob(r, 'image/png'))]);
      const local = { id: null, frame: frameId, taken: new Date().toISOString(), image: png ? URL.createObjectURL(png) : null, video: video ? URL.createObjectURL(video) : null };
      hang(frameId, shot, local);
      let saved = null;
      try {
        if (apiUrl('/api/yard/photos')) {
          if (!png) throw new Error('照片没生成');
          saved = await call('/api/yard/photos', { image: await dataUrl(png), video: video ? await dataUrl(video) : null, ...(frameId ? { frame: frameId } : {}) });
        }
        if (saved && hung.has(frameId)) hung.get(frameId).photo = saved;
      } catch (e) { status.error = e.message; }
      const F = frames.find(f => f.id === frameId);
      say(status.error ? `照片挂上了，但没存上：${status.error}。重开后会不见。`
        : saved ? `拍好了，挂在${F ? F.name : '墙'}上。` : '拍好了，挂在墙上了（这个页面没连着 Leswi，只到关掉为止）。');
      status.last = saved || local;
      if (stillShown) await wait(HOLD_MS);
      if (stillShown) { still.style.opacity = '0'; await new Promise(r => setTimeout(r, 500)); }
      putAway();
      return status.last;
    } catch (e) {
      status.error = e.message; say('这张没拍成：' + e.message);
      putAway();
      return null;
    } finally {
      if (recording) rec.stop();   // (called off in the count: the recording is let go, not saved)
      count.style.display = 'none'; status.busy = false; button.disabled = false; phase = null; stillShown = false;
    }
  }

  return { take, cancel, restore, hang, hung, status, button, frames, get phase() { return phase; } };
}
