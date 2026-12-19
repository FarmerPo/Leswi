// GPT's room-only shapes. Local recipe axes: bed head +x, chair back -z, lamp front +z.
export function bed({ box, colors: C, style }) {
  // Recessed dark plinth, pale shell and one continuous mattress, not a slatted crate.
  box(-0.90, 0, -0.50, 0.90, 0.12, 0.50, C.iron);
  box(-1.00, 0.12, -0.60, 1.00, 0.29, 0.60, C.plank2);
  box(-0.98, 0.29, -0.58, 0.96, 0.47, 0.58, C.sheet);
  box(-0.99, 0.34, -0.60, 0.45, 0.50, 0.60, C[style.cover || 'quilt']);
  box(-0.99, 0.34, -0.60, -0.92, 0.50, 0.60, C[style.cover2 || 'quilt2']);
  box(0.45, 0.46, -0.58, 0.56, 0.50, 0.58, C.sheet);
  box(0.50, 0.50, -0.30, 0.90, 0.60, 0.30, C.sheet);
  // Upholstered headboard, with a thin oak edge showing at its sides.
  box(0.94, 0.12, -0.60, 1.00, 0.93, 0.60, C.plank2);
  box(0.92, 0.30, -0.56, 0.95, 0.90, 0.56, C.cream);
}
export function chair({ box, colors: C }) {
  for (const x of [-0.20, 0.20]) for (const z of [-0.20, 0.20])
    box(x - 0.015, 0, z - 0.015, x + 0.015, 0.38, z + 0.015, C.iron);
  box(-0.23, 0.37, -0.23, 0.23, 0.40, 0.23, C.plank2);
  box(-0.225, 0.40, -0.225, 0.225, 0.43, 0.225, C.cream);
  for (const x of [-0.20, 0.20]) box(x - 0.015, 0.40, -0.23, x + 0.015, 0.85, -0.20, C.iron);
  box(-0.225, 0.56, -0.23, 0.225, 0.88, -0.20, C.cream);
}
export function lamp({ box, colors: C }) {
  // A floating-looking drawer on a recessed toe, and a small opal rectangular lamp.
  box(-0.19, 0, -0.17, 0.19, 0.09, 0.17, C.iron);
  box(-0.225, 0.09, -0.20, 0.225, 0.55, 0.20, C.plank2);
  box(-0.20, 0.15, 0.195, 0.20, 0.49, 0.205, C.cream2);
  box(-0.07, 0.45, 0.20, 0.07, 0.47, 0.225, C.iron);
  box(-0.15, 0.55, -0.12, 0.00, 0.57, 0.03, C.iron);
  box(-0.085, 0.57, -0.06, -0.065, 0.75, -0.04, C.iron);
  box(-0.185, 0.72, -0.11, 0.035, 0.84, 0.01, C.cream2);
  box(-0.17, 0.735, 0.005, 0.02, 0.825, 0.02, C.lamp);
}

export function floor({ box, colors: C, spec }) {
  const { width, depth } = spec.surface;
  box(0, -0.08, 0, width, 0, depth, C.floor);
  for (let x = 0; x < width; x += 0.24) {
    if (Math.round(x / 0.24) % 3 === 0)
      box(x, -0.08, 0, Math.min(width, x + 0.24), 0, depth, C.floor2);
  }
}
export function baseboard({ box, colors: C, spec }) {
  const { width } = spec.surface;
  // The former 0.9 m colour band becomes a wall-coloured face and a precise 10 cm oak skirting.
  box(0, 0, 0, width, 0.9, 0.034, C.sheet);
  box(0, 0, 0, width, 0.10, 0.034, C.plank2);
}

export function door({ box, colors: C, context }) {
  if (context.variant !== 'pocket') return false;
  // A complete 1.4 m leaf. Sliding, clipping and the fixed switch belong to the framework.
  box(-0.70, 0, -0.025, 0.70, 2.28, 0.025, C.plank2);
  box(-0.62, 0.13, -0.028, 0.62, 2.15, 0.028, C.cream2);
  box(-0.53, 0.20, -0.030, 0.23, 2.08, 0.030, C.cream);
  for (const x of [0.32, 0.41, 0.50])
    box(x, 0.20, -0.033, x + 0.034, 2.08, 0.033, C.plank2);
  // Flush finger pull on both faces: no projecting handle catches the wall pocket.
  for (const z of [-0.038, 0.031])
    box(-0.60, 0.95, z, -0.55, 1.14, z + 0.007, C.iron);
  if (context.sign) {
    box(-0.26, 1.42, 0.031, 0.10, 1.61, 0.043, C.cream2);
    box(-0.20, 1.49, 0.043, -0.03, 1.53, 0.05, C.plankD);
    box(0.015, 1.49, 0.043, 0.055, 1.53, 0.05, C.cream);
  }
}

export function rug({ box, colors: C }) {
  box(-0.8, 0, -0.6, 0.8, 0.012, 0.6, C.paper);
  for (const x of [-0.76, 0.67]) box(x, 0.012, -0.6, x + 0.09, 0.02, 0.6, C.seaD);
  for (let z = -0.48; z < 0.55; z += 0.12)
    box(-0.65, 0.012, z, 0.65, 0.017, z + 0.018, C.cream);
}
export function shelf({ box, colors: C }) {
  for (const x of [-0.43, 0.40]) box(x, 0, -0.12, x + 0.03, 0.13, 0.12, C.iron);
  box(-0.5, 0.10, -0.15, 0.5, 0.86, -0.125, C.cream);
  for (const x of [-0.5, 0.466]) box(x, 0.10, -0.15, x + 0.034, 0.9, 0.15, C.plank2);
  for (const y of [0.10, 0.46, 0.866]) box(-0.5, y, -0.15, 0.5, y + 0.034, 0.15, C.plank2);
  const bookColors = [C.seaD, C.paper, C.terracotta, C.cream, C.iron];
  for (const [level, y] of [0.134, 0.494].entries()) {
    for (let i = 0; i < 8; i++) {
      const x = -0.43 + i * 0.081, h = 0.21 + (i % 3) * 0.035;
      box(x, y, -0.10, x + 0.055, y + h, 0.11, bookColors[(i + level) % bookColors.length]);
      box(x + 0.008, y + h - 0.055, 0.11, x + 0.047, y + h - 0.037, 0.122, C.paper);
    }
    // A small horizontal stack at the right, rather than a repeating solid wall of spines.
    box(0.27, y, -0.09, 0.43, y + 0.045, 0.10, C.paper);
    box(0.28, y + 0.045, -0.08, 0.44, y + 0.08, 0.11, C.sea);
  }
}
export function plant({ box, colors: C }) {
  box(-0.15, 0, -0.15, 0.15, 0.06, 0.15, C.iron);
  box(-0.17, 0.06, -0.17, 0.17, 0.30, 0.17, C.cream2);
  box(-0.18, 0.27, -0.18, 0.18, 0.33, 0.18, C.terracotta);
  box(-0.14, 0.31, -0.14, 0.14, 0.335, 0.14, C.plankD);
  box(-0.018, 0.33, -0.018, 0.018, 1.35, 0.018, C.plankD);
  for (let i = 0; i < 6; i++) {
    const y = 0.58 + i * 0.125, s = i % 2 ? 1 : -1;
    box(Math.min(0, s * 0.22), y, -0.07, Math.max(0, s * 0.22), y + 0.055, 0.07, i % 2 ? C.leafLight : C.leaf);
    box(-0.065, y + 0.04, -0.18, 0.065, y + 0.08, 0.17, C.leaf);
  }
  box(-0.06, 1.30, -0.06, 0.06, 1.48, 0.06, C.leafLight);
}
export function scroll({ box, colors: C }) {
  // Framed abstract seascape, not a traditional calligraphy scroll.
  box(-0.25, 1.02, -0.04, 0.25, 1.93, 0.015, C.plank2);
  box(-0.215, 1.06, 0.015, 0.215, 1.89, 0.027, C.paper);
  box(-0.175, 1.14, 0.027, 0.175, 1.42, 0.034, C.seaD);
  box(-0.175, 1.42, 0.027, 0.175, 1.51, 0.034, C.sea);
  box(-0.175, 1.51, 0.027, 0.175, 1.57, 0.034, C.cream);
  box(0.04, 1.68, 0.027, 0.14, 1.78, 0.034, C.terracotta);
}
export function cushion({ box, colors: C }) {
  box(-0.27, 0, -0.27, 0.27, 0.045, 0.27, C.cream2);
  box(-0.255, 0.045, -0.255, 0.255, 0.11, 0.255, C.sea);
  box(-0.235, 0.11, -0.235, 0.235, 0.12, 0.235, C.cream);
  box(-0.034, 0.11, -0.034, 0.034, 0.12, 0.034, C.seaD);
}
export function lowtable({ box, colors: C }) {
  for (const x of [-0.33, 0.30]) for (const z of [-0.14, 0.11])
    box(x, 0, z, x + 0.03, 0.32, z + 0.03, C.iron);
  box(-0.40, 0.32, -0.20, 0.40, 0.35, 0.20, C.plank2);
  // Closed book and a small ceramic cup stay inside the shared 45 cm envelope.
  box(-0.31, 0.35, -0.12, -0.05, 0.38, 0.09, C.seaD);
  box(-0.29, 0.38, -0.11, -0.07, 0.402, 0.08, C.paper);
  box(0.13, 0.35, -0.075, 0.24, 0.43, 0.035, C.cream2);
  box(0.147, 0.42, -0.058, 0.223, 0.432, 0.018, C.plankD);
}
