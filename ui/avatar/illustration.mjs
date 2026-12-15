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
  shape(ctx,'M-10 -13 Q-13 8 -15 14 L-17 29 Q-16 33 -12 30 L-6 19 L-2 37 Q2 44 4 38 L4 30 L9 43 Q12 45 14 42 L13 35 L18 41 Q23 42 21 35 L15 20 L25 33 Q29 35 28 30 Q23 14 12 5 L9 -13Z',
    ramp(ctx,-16,22,['#e9aca5','#ffe6dd','#fff3ec','#f4c4bd']),'#734c5f',1.7);
  ctx.restore();
}
