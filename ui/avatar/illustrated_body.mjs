import { TAU, WALK_HZ, footPath, validPose } from './locomotion.mjs';
import { SEAT_RATIO, renderScale } from './avatar_motion.mjs';
import { shape, ramp, oval, drawHand } from './illustration.mjs';

const ink = '#211b42', gold = '#ffda9e', trim = '#c2aaf9';
const silk = ['#2f2755','#615491','#493c75','#29224d'];

function star(ctx, x, y, size) {
  ctx.save();
  ctx.translate(x,y); ctx.scale(size, size);
  shape(ctx, 'M0 -1 Q.13 -.13 .85 0 Q.13 .15 0 1 Q-.13 .14 -.85 0 Q-.13 -.13 0 -1Z', gold, null);
  ctx.restore();
}

function leg(ctx, hip, knee, foot, tilt, facing, rear) {
  const segment = (from, to, draw) => {
    const x = to[0] - from[0], y = to[1] - from[1];
    ctx.save(); ctx.translate(...from); ctx.rotate(-Math.atan2(x, y));
    ctx.scale(1, Math.hypot(x,y) / 180);
    draw(); ctx.restore();
  };
  const colors = rear ? ['#292443','#535075','#353353'] : ['#474467','#8382a6','#48466c'];
  segment(hip, knee, () => {
    shape(ctx,'M-41 -12 C-44 40 -32 143 -29 183 Q0 208 29 182 Q32 141 41 65 39 -12Z',
      ramp(ctx,-42,42,colors),ink);
    shape(ctx,'M-36 108 Q1 121 36 108 L34 119 Q1 132 -34 119Z','#18153755',null);
  });
  segment(knee, foot, () => {
    shape(ctx,'M-29 -4 C-28 29 -31 48 -26 81 Q-17 123 -19 187 H19 Q16 147 26 85 Q34 41 29 -4',
      ramp(ctx,-30,30,colors), ink);
    shape(ctx,'M-17 8 Q-26 47 -13 100 Q-13 45 -9 13 Z','#d9d6ff38',null);
  });
  ctx.save();
  ctx.translate(...foot); ctx.rotate(tilt); ctx.scale(facing,1);
  shape(ctx,'M-25 -57 Q0 -49 25 -57 L27 -8 C29 3 54 8 55 24 Q58 40 17 41 L-27 37Z',
    ramp(ctx,-25,50,['#191735','#403963','#4b4578','#241f47']),ink,3);
  shape(ctx,'M-26 25 Q21 39 56 22 L56 32 Q43 47 -26 39Z','#1a1939',ink);
  shape(ctx,'M-28 -67 Q0 -59 29 -67 L28 -50 Q0 -41 -27 -50Z',trim, ink);
  shape(ctx,'M-23 -32 L31 -17 L30 -6 L-25 -21Z','#afa4dc',ink);
  shape(ctx,'M-18 -46 L-14 17 M-19 22 Q32 31 51 20',null,'#c2aae2',2);
  shape(ctx,'M5 -22 L16 -35 L28 -19 L14 -6Z',gold,ink,2);
  shape(ctx,'M10 -22 L16 -29 L23 -20 L15 -12Z','#8c6bcf',null);
  oval(ctx,33,12,10,3,'#dbd8ff50',.18);
  ctx.restore();
}

function skirt(ctx, sitting, swing, waist) {
  ctx.save();
  ctx.scale(waist / 150, 1);
  ctx.save();
  ctx.rotate(swing * -.034);
  if (sitting) ctx.scale(1.05,.68);
  shape(ctx,'M-142 -12 Q-165 44 -194 128 Q0 209 194 128 Q165 44 142 -12Z',
    ramp(ctx,-175,175,silk),ink,3);
  for (let i=-4; i<=4; i++) {
    ctx.save();
    ctx.translate(i*32,-4);
    ctx.transform(1,0,i*.084,1-i*i*.011,0,0);
    shape(ctx,'M-12 16 L-23 155 L-15 160 L3 7Z','#140f357d',null);
    shape(ctx,'M-3 6 L-9 145 L3 149 L10 7Z','#d2c5ff19',null);
    ctx.restore();
  }
  shape(ctx,'M-190 115 Q0 193 190 115 L194 129 Q0 212 -194 129Z','#9e8adf',ink);
  shape(ctx,'M-184 104 Q0 181 184 104',null,'#ddd1ff',2);
  for(let i=-4;i<=4;i++) star(ctx,i*40,125-i*i*1.8,i%2 ? 5 : 8);
  ctx.restore();
  shape(ctx,'M-151 -15 Q0 1 151 -15 L155 21 Q0 45 -155 21Z','#262045',ink,3);
  shape(ctx,'M-151 -9 Q0 8 151 -9 M-154 15 Q0 39 154 15',null,'#957bbd',2);
  for (const side of [-1,1]) {
    ctx.save(); ctx.scale(side,1);
    shape(ctx,'M15 10 Q79 69 133 15 M74 16 Q105 49 150 19',null,gold,2);
    star(ctx,77,42,10);
    ctx.restore();
  }
  shape(ctx,'M0 -16 L29 9 L0 42 L-29 9Z',gold,ink,2);
  shape(ctx,'M0 -7 L20 10 L0 32 L-20 10Z',ramp(ctx,-20,20,['#865ccc','#ddd8ff','#7356b1']),null);
  star(ctx,0,9,9);
  ctx.restore();
}

function sleeve(ctx, side, waist, angle, handAngle) {
  ctx.save();
  ctx.translate(side*(waist+21),-30);
  ctx.scale(side,1);
  shape(ctx,'M-51 -101 Q-23 -101 -9 -78 C10 -55 34 -29 29 3 Q28 28 -14 27 Q-38 6 -43 -40',
    ramp(ctx,-50,30,silk),ink,2);
  ctx.rotate(angle);
  shape(ctx,'M-29 2 C-28 -37 27 -33 30 -2 Q31 48 39 96 Q6 114 -38 99 Q-27 48 -29 2Z',
    ramp(ctx,-35,38,silk),ink);
  shape(ctx,'M-21 5 Q-13 37 20 42 Q3 45 -22 29 M27 50 Q2 74 -20 73 Q8 84 29 61',
    '#201c4b53',null);
  shape(ctx,'M-34 79 Q0 93 36 77',null,trim,3);
  star(ctx,10,64,11);
  drawHand(ctx,1,114,1,handAngle);
  shape(ctx,'M-38 91 Q0 104 38 91 L38 109 Q-3 120 -37 109Z',trim,ink);
  shape(ctx,'M-37 106 Q0 116 37 105 L41 121 Q30 127 24 120 Q17 129 5 123 Q-9 131 -20 122 Q-28 128 -41 120Z','#eee8ff',ink);
  oval(ctx,11,103,5,5,gold);
  ctx.restore();
}

// The bundled portraits end at the waist. Their eyes, lips and hair remain
// independent layers. Draw the rest of the outfit and articulate the legs
// around the same physical contact points as the VRM camera.
export function dressPortrait(viewer) {
  const surface = viewer.svg || viewer.surface;
  const host = surface.parentElement;
  const layer = document.createElement('canvas');
  layer.className = 'avatar-outfit';
  layer.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none';
  layer.setAttribute('aria-hidden', 'true');
  surface.after(layer);
  const ctx = layer.getContext('2d');
  const originalRender = viewer.render.bind(viewer);
  const originalDispose = viewer.dispose.bind(viewer);
  const originalResize = viewer.resize.bind(viewer);
  let elapsed = 0, height = 0, width = 0, dpr = 1, unit = 1, center = 0;

  const waist = viewer.svg ? 154 : 139;
  // The seat bears the thighs. The belt sits above it, never on the edge.
  const hipY = () => viewer.pose === 'sitting' ? height * SEAT_RATIO - 73 * unit : height * .97 - 413 * unit;

  function resize() {
    height = host.clientHeight || viewer.canvas.clientHeight || 420;
    width = host.clientWidth || viewer.canvas.clientWidth || 320;
    dpr = renderScale(width, height);
    layer.width = Math.round(width * dpr);
    layer.height = Math.round(height * dpr);
    center = width / 2;
    unit = Math.min(height / 1000, width / 658);
    const upperH = unit * (viewer.svg ? 514 : 540), upperW = unit * 455;
    const cut = hipY() + unit * (viewer.svg ? 6 : 19);
    Object.assign(surface.style, { top: (cut - upperH) + 'px', left: (center - upperW / 2) + 'px',
      right: 'auto', bottom: 'auto', height: upperH + 'px', width: upperW + 'px', transformOrigin: '50% 98%' });
    viewer.feetRatio = viewer.pose === 'sitting' ? SEAT_RATIO : .97;
    if (!viewer.svg) originalResize();
  }

  function drawBody(t, cues) {
    const seated = viewer.pose === 'sitting', walking = viewer.pose === 'walking';
    const phase = t * WALK_HZ, beat = phase * TAU;
    const direction = viewer.direction === -1 ? -1 : 1;
    const bob = walking ? 8 * Math.cos(2 * beat) : 0;
    const swing = walking ? Math.sin(beat) : 0, sway = swing * 5;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.translate(center, hipY());
    ctx.scale(unit, unit);
    ctx.lineCap = ctx.lineJoin = 'round';
    const lean = seated ? 4.5 + .62 * Math.sin(t * 1.7) : 0;
    surface.style.transform = 'translate(' + (sway * unit) + 'px,' + (bob * unit) + 'px) rotate(' + (lean + sway * .26) + 'deg)';
    if (!seated) oval(ctx,0,408,123,8,'#0d0a3825');
    for (const side of [-1, 1]) {
      const path = footPath(phase + (side > 0 ? .5 : 0));
      const reach = walking ? path.reach * direction : 0;
      const lift = walking ? path.lift : 0;
      const x = side * (walking ? 38 : 46);
      const knee = [seated ? 12 + side * 29 : x + reach * 41 + direction * lift * 51,
        seated ? 91 : 195 + bob / 2 - lift * 27];
      const foot = [x + (seated ? 24 + 18 * Math.sin(t * 2 + side) : reach * 89 + side * 6),
        seated ? 335 + side * 6 + 8 * Math.sin(t * 2 + side) : 372 - lift * 77];
      leg(ctx,[x + sway, bob],knee,foot,-path.toe * (walking ? .24 : 0) * direction,
        walking ? direction : side,side === -1);
    }
    ctx.translate(sway, bob);
    skirt(ctx,seated,swing,waist);
    const u = Math.max(0,Math.min(1,(performance.now() - (cues?.waveStartedAt ?? -Infinity)) / 1600));
    const wave = Math.sin(Math.min(1, 5*u, 5*(1-u)) * Math.PI / 2);
    for (const side of [-1,1]) {
      const raise = side < 0 ? wave : 0;
      const rest = seated ? 1.19 - side * .045 : -.12 - side * swing * .17;
      sleeve(ctx,side,waist,rest*(1-raise)-raise*(2.45+.16*Math.sin(u*23)),.13-raise*(.86+.24*Math.cos(u*23)));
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
