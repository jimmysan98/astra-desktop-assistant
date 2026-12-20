// Canvas primitives shared by the articulated, full-length costumes.
// Only constant outline strings belong here. Animated poses use transforms.
const ink = '#1d203e';
const paths = new Map();
export function shape(ctx, d, fill, stroke = ink, width = 2) {
  if (!paths.has(d)) paths.set(d, new Path2D(d));
  const p = paths.get(d);
  if (fill) { ctx.fillStyle = fill; ctx.fill(p); }
  if (stroke) { ctx.lineWidth = width; ctx.strokeStyle = stroke; ctx.stroke(p); }
}
export function ramp(ctx, left, right, colors) {
  const g = ctx.createLinearGradient(left, 0, right, 0);
  colors.forEach((c, i) => g.addColorStop(i / (colors.length - 1), c));
  return g;
}
export function oval(ctx, x, y, rx, ry, fill, angle = 0) {
  ctx.beginPath(); ctx.ellipse(x, y, rx, ry, angle, 0, Math.PI * 2);
  ctx.fillStyle = fill; ctx.fill();
}

export function drawHand(ctx, x, y, side, rotation) {
  ctx.save(); ctx.translate(x,y); ctx.rotate(rotation); ctx.scale(side,1);
  // An open contour blends into the forearm. The fingers taper together
  // instead of spreading away from the wrist in a permanent wave.
  shape(ctx,'M-10 -5 C-10 5 -14 8 -14 15 L-15 23 C-15 27 -12 27 -10.5 24 L-7 16 ' +
    'C-7 22 -6 30 -4 36 C-3 40 1 40 1 36 L0 25 L3 39 C4 43 8 42 8 38 L6 24 ' +
    'L10 36 C11 40 15 39 14 35 L11 21 L16 30 C18 33 21 31 20 28 ' +
    'C18 22 15 17 14 12 C12 5 10 2 10 -5',
    ramp(ctx,-14,20,['#efb8b0','#ffe4da','#fff1eb','#f9d5cc']),'#895968',1.05);
  shape(ctx,'M-11 10 Q-9 15 -7 16 L-10 21 Q-9 16 -11 10 M-4 18 Q6 21 13 16 Q7 23 -4 18',
    '#d9827738',null);
  shape(ctx,'M-6 8 Q-2 4 4 5 M3 23 L5 32 M-4 23 L-3 30',null,'#fff9f4bb',1.2);
  ctx.restore();
}
