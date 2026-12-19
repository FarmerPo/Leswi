// Speech bubbles over people's heads. DOM only; the page decides who speaks and when.
import * as THREE from 'three';

const MARGIN = 12;
const GAP = 6;

// Split long speech into readable turns, including lines with explicit breaks.
function pages(text) {
  const parts = [];
  let part = '', breaks = 0;
  for (const ch of text) {
    if (part.length >= 90 || (ch === '\n' && breaks >= 4)) {
      parts.push(part);
      part = ''; breaks = 0;
    }
    part += ch;
    if (ch === '\n') breaks++;
  }
  if (part) parts.push(part);
  return parts;
}

export function makeBubbles(camera, canvas) {
  const layer = document.createElement('div'); layer.id = 'yard-bubbles';
  layer.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:9;overflow:hidden';
  const style = document.createElement('style');
  style.textContent = '.yard-bubble[data-speaker]::before{content:attr(data-speaker);display:block;font-weight:bold;color:#57634c;font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}';
  layer.append(style);
  document.body.append(layer);
  const live = new Map(), v = new THREE.Vector3();

  // anchor() returns the world point the bubble's tail points at (above the speaker's head).
  function show(key, anchor, text, seconds, speaker = '', onSpeak) {
    let B = live.get(key);
    if (!B) {
      const el = document.createElement('div'); el.className = 'yard-bubble';
      el.style.cssText = 'position:absolute;box-sizing:border-box;width:max-content;min-width:min(180px,calc(100vw - 24px));max-width:min(282px,calc(100vw - 24px));padding:6px 11px;border-radius:12px;background:#fffdf6f2;color:#2a2a2a;' +
        'font:14px/1.45 "Microsoft YaHei",sans-serif;box-shadow:0 2px 8px #0005;left:0;top:0;white-space:pre-wrap;overflow-wrap:anywhere';
      layer.append(el); B = { el, queue: [] }; live.set(key, B);
    }
    B.anchor = anchor;
    if (speaker) {
      if (!B.el.dataset.speaker) B.until = 0;
      B.el.dataset.speaker = speaker;
      pages(text).forEach((part, i) => B.queue.push({ text: part, seconds, onSpeak: i === 0 ? onSpeak : null }));
    } else {
      delete B.el.dataset.speaker;
      B.queue = [{ text, seconds, onSpeak }]; B.until = 0;
    }
    update();
    return B.el;
  }
  function hide(key) { const B = live.get(key); if (B) { B.el.remove(); live.delete(key); } }
  function update() {
    if (!live.size) return;
    const now = performance.now(), placed = [];
    for (const [key, B] of live) {
      if (B.until > now) continue;
      if (!B.queue.length) { hide(key); continue; }
      const { text, seconds, onSpeak } = B.queue.shift();
      B.el.textContent = text;
      B.until = now + 1000 * (seconds ?? Math.min(16, 3 + text.length * 0.18));
      B.onSpeak = onSpeak;
    }
    if (!live.size) return;
    const rect = canvas.getBoundingClientRect();
    for (const B of live.values()) {
      v.copy(B.anchor()).project(camera);
      const behind = v.z > 1;
      // Behind the camera the projection mirrors; push it to the bottom edge on the correct side instead.
      let x = rect.left + (behind ? -v.x : v.x) * rect.width / 2 + rect.width / 2, y = behind ? rect.bottom : rect.top + (1 - v.y) * rect.height / 2;
      const w = B.el.offsetWidth, h = B.el.offsetHeight;
      // Close up the head leaves the top of the screen; keep the whole bubble inside the view.
      x = Math.round(Math.min(rect.right - MARGIN - w, Math.max(rect.left + MARGIN, x - w / 2)));
      y = Math.round(Math.min(rect.bottom - MARGIN - h, Math.max(rect.top + MARGIN, y - h)));
      const overlaps = p => x < p.right + GAP && x + w + GAP > p.x;
      const free = top => top >= rect.top + MARGIN && top + h <= rect.bottom - MARGIN &&
        !placed.some(p => overlaps(p) && top < p.bottom + GAP && top + h + GAP > p.y);
      if (!free(y)) {
        const options = placed.flatMap(p => [p.y - GAP - h, p.bottom + GAP]);
        const top = options.sort((a, b) => Math.abs(a - y) - Math.abs(b - y)).find(free);
        if (top === undefined) {
          // If the column is full, wait for room without spending the line's reading time.
          B.el.style.visibility = 'hidden';
          B.until += now - (B.last ?? now); B.last = now;
          continue;
        }
        y = top;
      }
      B.last = now;
      B.onSpeak?.(); B.onSpeak = null;
      placed.push({ x, y, right: x + w, bottom: y + h });
      B.el.style.visibility = '';
      B.el.style.transform = `translate(${x}px,${y}px)`;
    }
  }
  return { show, hide, update, get count() { return live.size; }, text: key => live.get(key)?.el.textContent ?? null, element: key => live.get(key)?.el ?? null };
}
