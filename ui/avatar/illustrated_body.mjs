import { TAU, WALK_HZ, footPath, validPose } from './locomotion.mjs';
import { SEAT_RATIO } from './avatar_motion.mjs';

// The bundled portraits end at the waist. Their eyes, lips and hair remain
// independent layers. Draw the rest of the outfit and articulate the legs
// around the same physical contact points as the VRM camera.
export function dressPortrait(viewer, kujira = false) {
  const surface = viewer.svg || viewer.surface;
  const host = surface.parentElement;
  const layer = document.createElement('canvas');
  layer.className = 'avatar-outfit';
  layer.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none';
  layer.setAttribute('aria-hidden', 'true');
  host.insertBefore(layer, surface);
  const ctx = layer.getContext('2d');
  const originalRender = viewer.render.bind(viewer);
  const originalDispose = viewer.dispose.bind(viewer);
  const originalResize = viewer.resize.bind(viewer);
  let elapsed = 0, height = 0, width = 0, dpr = 1, unit = 1, center = 0;
  const dark = kujira ? '#191d38' : '#282048';
  const coat = kujira ? '#343b68' : '#51437c';
  const accent = kujira ? '#a6dfff' : '#c3abff';
  const edge = kujira ? '#edeaf9' : '#b398ed';
  const ink = '#191934';

  function resize() {
    height = host.clientHeight || viewer.canvas.clientHeight || 420;
    width = host.clientWidth || viewer.canvas.clientWidth || 320;
    dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    layer.width = Math.round(width * dpr);
    layer.height = Math.round(height * dpr);
    center = width / 2;
    unit = Math.min(height / 1000, width / 535);
    const seated = viewer.pose === 'sitting';
    const hip = height * (seated ? SEAT_RATIO : .97) - (seated ? 0 : 413 * unit);
    const upperH = unit * (kujira ? 625 : 514);
    const upperW = unit * (kujira ? 625 * 2 / 3 : 455);
    const cut = hip + unit * (kujira ? 99 : 6);
    if (kujira) viewer.player.view.fit = 'whole';
    Object.assign(surface.style, { top: (cut - upperH) + 'px', left: (center - upperW / 2) + 'px',
      right: 'auto', bottom: 'auto', height: upperH + 'px', width: upperW + 'px', transformOrigin: '50% 85%' });
    viewer.feetRatio = seated ? SEAT_RATIO : .97;
    if (!viewer.svg) originalResize();
  }

  function limb(points, color, size) {
    ctx.lineCap = ctx.lineJoin = 'round';
    ctx.beginPath();
    for (const [x, y] of points) ctx.lineTo(x, y);
    ctx.lineWidth = size;
    ctx.strokeStyle = color;
    ctx.stroke();
  }
  function shape(d, fill, stroke = ink, weight = 3) {
    const path = new Path2D(d);
    ctx.fillStyle = fill;
    ctx.fill(path);
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.lineWidth = weight;
      ctx.stroke(path);
    }
  }
  function ellipse(x, y, rx, ry, fill) {
    ctx.fillStyle = fill;
    ctx.beginPath();
    ctx.ellipse(x, y, rx, ry, 0, 0, TAU);
    ctx.fill();
  }

  function drawBody(t, cues) {
    const seated = viewer.pose === 'sitting', walking = viewer.pose === 'walking';
    const phase = t * WALK_HZ, beat = phase * TAU;
    const direction = viewer.direction === -1 ? -1 : 1;
    const bob = walking ? 8 * Math.cos(2 * beat) : 0;
    const sway = walking ? Math.sin(beat) * 5 : 0;
    const hip = height * (seated ? SEAT_RATIO : .97) - (seated ? 0 : 413 * unit);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.translate(center, hip);
    ctx.scale(unit, unit);
    surface.style.transform = 'translate(' + (sway * unit) + 'px,' + (bob * unit) + 'px) rotate(' + (sway * .26) + 'deg)';
    if (!seated) ellipse(0, 408, 140, 10, '#0d0a3825');
    for (const side of [-1, 1]) {
      const path = footPath(phase + (side > 0 ? .5 : 0));
      const reach = walking ? path.reach * direction : 0;
      const lift = walking ? path.lift : 0;
      const x = side * (walking ? 47 : 55);
      const kneeX = x + (seated ? 23 : reach * 41 + direction * lift * 51);
      const kneeY = seated ? 72 : 195 + bob / 2 - lift * 27;
      const footX = x + (seated ? 18 + 16 * Math.sin(t * 2 + side) : reach * 89 + side * 6);
      const footY = seated ? 267 + 9 * Math.sin(t * 2 + side) : 372 - lift * 77;
      const leg = [[x + sway, bob], [kneeX, kneeY], [footX, footY]];
      limb(leg, ink, 65);
      limb(leg, side === -1 ? '#343451' : '#484867', 57);
      limb([[kneeX - 14, kneeY], [footX - 14, footY]], '#9295c646', 8);
      ctx.save();
      ctx.translate(footX, footY);
      ctx.rotate(-path.toe * (walking ? .24 : 0) * direction);
      ctx.scale(walking ? direction : side, 1);
      shape('M-32 -43 L28 -43 L30 -5 Q72 3 60 32 Q28 43 -32 34Z', dark);
      shape('M-33 24 Q12 30 61 22 L60 35 Q14 43 -32 38Z', edge, ink, 2);
      shape('M-35 -54 Q0 -44 33 -54 L33 -34 Q-4 -26 -35 -34Z', coat);
      limb([[-22, -43], [24, -43]], accent, 5);
      ellipse(17, 3, 7, 7, '#f4d39a');
      ctx.restore();
    }
    ctx.translate(sway, bob);
    const hem = seated ? 99 : 138;
    const size = kujira ? 160 : 184;
    const fill = ctx.createLinearGradient(-size, 0, size, 0);
    fill.addColorStop(0, dark); fill.addColorStop(.45, coat); fill.addColorStop(1, dark);
    ctx.save();
    ctx.scale(size / 180, hem / 138);
    shape('M-124 -28 Q-146 5 -180 108 Q-90 151 0 137 Q90 151 180 108 Q146 5 124 -28Z', fill);
    for (const x of [-130,-88,-44,44,88,130]) {
      limb([[x * .7, 0], [x, 113]], '#0c112b4d', 8);
    }
    shape('M-176 101 Q0 154 176 101 L180 111 Q0 164 -180 111Z', edge, null);
    if (kujira) {
      shape('M-94 -10 L-117 108 Q-53 141 0 130 Q53 141 117 108 L94 -10Z', '#f5f2fd', '#c9c6df');
      for (let x = -99; x <= 100; x += 18) ellipse(x, 128 - x*x*.0015, 12, 9, '#e5e2f5');
    } else {
      shape('M-161 -15 L161 -15 L150 29 Q0 52 -150 29Z', dark);
      shape('M0 -2 L20 15 L0 35 L-20 15Z', '#f8d394');
      shape('M0 5 L12 15 L0 27 L-12 15Z', accent, null);
    }
    ctx.restore();
    const wave = Number.isFinite(cues?.waveStartedAt) ? (performance.now() - cues.waveStartedAt) / 1600 : 0;
    for (const side of [-1,1]) {
      if (kujira && !(side < 0 && wave > 0 && wave < 1)) continue;
      const raising = side < 0 && kujira ? Math.min(1, wave * 5, (1 - wave) * 5) : 0;
      const hand = [side * (178 + (walking ? 24 * Math.cos(beat + side) : 9)
        + raising * (38 + 15 * Math.cos(wave * 21))), 48 - raising * 230];
      if (seated) hand[1] -= 35;
      const sleeve = [[side * 124, -110], [side * 174, -40], hand];
      limb(sleeve, ink, 68); limb(sleeve, coat, 61);
      ellipse(hand[0], hand[1] + (raising > .4 ? -18 : 17), 24, 34, '#f8d8d1');
      limb([[hand[0]-24, hand[1]], [hand[0]+24, hand[1]]], edge, 16);
    }
  }

  viewer.dressed = true;
  viewer.resize = resize;
  viewer.setPose = name => {
    const pose = validPose(name) ? name : 'standing';
    if (viewer.pose === pose) return;
    viewer.pose = pose;
    resize();
  };
  viewer.render = (dt, cues) => {
    elapsed += Math.min(dt, .1);
    drawBody(elapsed, cues);
    originalRender(dt, cues);
  };
  viewer.dispose = () => {
    layer.remove();
    window.removeEventListener('resize', resize);
    originalDispose();
  };
  window.addEventListener('resize', resize);
  resize();
}
