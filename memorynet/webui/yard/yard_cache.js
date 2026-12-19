// Binary arrays stay binary on disk and between the worker and the view.
import * as THREE from './three/three.module.js';

export function writeGeometry(g) {
  const attr = (a, array = a.array) => ({ array, size: a.itemSize, normalized: a.normalized });
  const source = g.userData.pocketSource; // Never persist a transient aperture clip as the owner's original drawing.
  return { attributes: Object.fromEntries(Object.entries(g.attributes).map(([k, a]) => [k, attr(a, k === 'position' && source ? source.positions : a.array)])),
    index: attr(g.index, source?.indices || g.index.array), times: Object.fromEntries(Object.entries(g.userData.timeColors || {}).map(([k, a]) => [k, attr(a)])) };
}
export function readGeometry(row) {
  const g = new THREE.BufferGeometry(), attr = a => new THREE.BufferAttribute(a.array, a.size, a.normalized);
  for (const [k, a] of Object.entries(row.attributes)) g.setAttribute(k, attr(a));
  g.setIndex(attr(row.index));
  if (Object.keys(row.times).length) {
    g.userData.timeColors = Object.fromEntries(Object.entries(row.times).map(([k, a]) => [k, attr(a)]));
    g.setAttribute('color', g.userData.timeColors.dusk);
    g.userData.lampSurface = { normal: g.attributes.normal, yardAlbedo: g.attributes.yardAlbedo };
    g.addEventListener('dispose', () => {
      for (const [k, a] of Object.entries(g.userData.timeColors)) g.setAttribute('yard_' + k, a);
      for (const [k, a] of Object.entries(g.userData.lampSurface)) g.setAttribute(k, a);
    });
  }
  g.computeBoundingSphere(); g.boundingSphere.radius += 1;
  return g;
}

export async function encodeCache(value) {
  const arrays = [], seen = new Map();
  const json = JSON.stringify(value, (key, v) => {
    if (Array.isArray(v) && (v.water || v.bridge)) return { $list: [...v], water: v.water, bridge: v.bridge };
    if (!ArrayBuffer.isView(v)) return v;
    // Decoding creates distinct views of shared bytes; deduplicate those again when saving a relit yard.
    let views = seen.get(v.buffer);
    if (!views) seen.set(v.buffer, views = new Map());
    const span = `${v.byteOffset}:${v.byteLength}`;
    if (!views.has(span)) { views.set(span, arrays.length); arrays.push(v); }
    return { $array: views.get(span), type: v.constructor.name, length: v.length };
  });
  const header = new TextEncoder().encode(json), prefix = new Uint32Array([header.length]);
  const parts = [prefix, header];
  for (const a of arrays) parts.push(new Uint32Array([a.byteLength]), a);
  return new Response(new Blob(parts).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer();
}
export async function decodeCache(buffer) {
  const bytes = new Uint8Array(await new Response(new Blob([buffer]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer());
  const view = new DataView(bytes.buffer), size = view.getUint32(0, true), arrays = [];
  const json = new TextDecoder().decode(bytes.subarray(4, 4 + size));
  for (let offset = 4 + size; offset < bytes.length;) {
    const n = view.getUint32(offset, true); offset += 4;
    arrays.push(bytes.slice(offset, offset + n).buffer); offset += n;
  }
  const types = { Uint8Array, Int16Array, Uint16Array, Uint32Array, Float32Array, Float64Array };
  return JSON.parse(json, (key, v) => v && Object.hasOwn(v, '$array') ? new types[v.type](arrays[v.$array], 0, v.length) :
    v?.$list ? Object.assign(v.$list, { water: v.water, bridge: v.bridge }) : v);
}

export function pageToken() {
  let token = new URL(location.href).searchParams.get('t');
  if (!token && typeof window !== 'undefined' && window.parent !== window) {
    try { if (window.parent.location.origin === location.origin) token = new URL(window.parent.location.href).searchParams.get('t'); } catch {}
  }
  return token;
}
