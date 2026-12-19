// Alternate: dark archive desk, broad stepped trestles, brass drawer pulls, a deep cream terminal.
// Original voxel recipe. References and choice are recorded in the second-pass design note.
import { FURNITURE_SPEC as S } from '../furniture_spec.js';
export const colors = {};
export function draw(kind, { box, colors: C }) {
  if (!['desk', 'computer'].includes(kind)) return false;
  const b = (a, z, color) => box(...a, ...z, C[color]);
  const top = S.desk.top;
  if (kind === 'desk') {
    b([-0.6, top - 0.05, -0.3], [0.6, top, 0.3], 'plankD');
    for (let x = -0.56; x < 0.56; x += 0.14)
      b([x, top - 0.017, -0.28], [x + 0.12, top, 0.28], 'plank');
    // Stepped side supports read as two arches; the centre and knees stay open.
    for (const x of [-0.58, 0.50]) {
      b([x - 0.01, 0, -0.28], [x + 0.09, 0.05, 0.28], 'iron');
      for (const z of [-0.25, 0.19]) {
        b([x, 0.05, z], [x + 0.08, 0.16, z + 0.06], 'plankD');
        b([x + 0.015, 0.16, z], [x + 0.065, top - 0.05, z + 0.06], 'timberD');
        b([x + 0.015, 0.16, z], [x + 0.065, 0.195, z + 0.06], 'brass');
      }
      b([x, top - 0.12, -0.27], [x + 0.08, top - 0.05, 0.27], 'plankD');
    }
    for (const x of [-0.49, 0.36]) {
      b([x, 0.54, -0.20], [x + 0.13, top - 0.05, 0.24], 'timberD');
      b([x + 0.01, 0.56, 0.24], [x + 0.12, 0.67, 0.26], 'plank');
      b([x + 0.035, 0.60, 0.26], [x + 0.095, 0.62, 0.28], 'brass');
    }
  } else {
    const [x0, y0, z0, x1, y1, z1] = S.computer.keyboard.bounds;
    b([x0 - 0.015, y0, z0 - 0.015], [x1 + 0.015, y1, z1], 'timberD');
    for (let x = -0.22; x < 0.22; x += 0.04) for (const z of [0.19, 0.23, 0.27])
      b([x, y1 - 0.009, z], [x + 0.027, y1, z + 0.025], 'cream2');
    b([-0.08, y1 - 0.009, 0.275], [0.08, y1, 0.295], 'brass');
    b([-0.28, 0.85, -0.27], [0.28, 1.23, -0.14], 'cream2');
    b([-0.26, 0.86, -0.15], [0.26, 1.21, -0.13], 'timberD');
    b([-0.24, 0.88, -0.145], [0.24, 1.18, -0.13], 'iron');
    for (const [y, end] of [[1.13, 0.14], [1.08, 0.04], [1.03, 0.17]])
      b([-0.19, y, -0.15], [end, y + 0.022, -0.121], 'cream');
    b([-0.19, 0.95, -0.15], [-0.16, 0.975, -0.121], 'brass');
    b([-0.04, top, -0.23], [0.04, 0.86, -0.15], 'timberD');
    b([-0.15, top, -0.25], [0.15, top + 0.02, -0.05], 'plankD');
  }
  return true;
}
