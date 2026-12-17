// Seated Kujira, an adaptation of the user's reference. See assets/characters/CREDITS.md.
import { SEAT_RATIO } from './avatar_motion.mjs';

// The three registered cels share the same seat, hem, hands-at-rest and shoe coordinates.
// Anchor the load-bearing pleats. The lower lace hangs over the ledge.
const edge = 1130;
const tail = new Path2D('M0 1060H146L142 1100L187 1175L423 1280V1536H0Z');
const legs = new Path2D('M633 1193L851 1193L939 1536H635Z');
const palm = new Path2D('M177 240H307L292 307L322 306L309 379L299 398L269 417L239 392L177 336Z');
const eyes = new Path2D('M435 243L497 235L527 260L552 224L607 212L605 267L555 279L533 267L496 296L454 287Z');

export async function loadSeat() {
  return Promise.all(['seat','hug','wave'].map(async name => {
    const art = new Image();
    art.src = new URL('./assets/characters/kujira-' + name + '.png', import.meta.url).href;
    await art.decode();
    return art;
  }));
}

function joint(ctx, art, mask, x, y, angle, box) {
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(angle);
  ctx.translate(-x, -y);
  ctx.clip(mask);
  ctx.drawImage(art, ...box, ...box);
  ctx.restore();
}

// Keep the static layer at the current display resolution. In particular,
// software WebView2 must not resample 1.57 M pixels for every pointer event.
function bodyLayer(viewer, art, waving, resolution) {
  const width = Math.min(1024, Math.max(64, Math.ceil(1024 * resolution / 2)*2));
  const cached = viewer.seatedBody;
  if (cached?.art === art && cached.canvas.width === width) return cached.canvas;
  const canvas = cached?.canvas || document.createElement('canvas');
  canvas.width = width;
  canvas.height = width * 1.5;
  const ctx = canvas.getContext('2d');
  ctx.scale(width/1024, width/1024);
  ctx.imageSmoothingQuality = 'high';
  const body = new Path2D();
  body.rect(0,0,1024,1536);
  body.addPath(tail, new DOMMatrix().translate(0,12));
  body.addPath(legs, new DOMMatrix().translate(0,12));
  if (waving) body.addPath(palm);
  ctx.clip(body,'evenodd');
  ctx.drawImage(art,0,0);
  viewer.seatedBody = {canvas, art};
  return canvas;
}

function expression(viewer, t, hugging, waving) {
  const { ctx, weights:w, seatArt:[idle, hug, wave] } = viewer;
  const blink = w.blink ?? Math.max(0, 1 - Math.abs(t % 4.2 - 3.77) * 10);
  if (!hugging && (blink > .4 || w.happy > .4)) {
    ctx.save();
    ctx.clip(eyes);
    ctx.drawImage(hug, 424, 208, 194, 90, 424, 208, 194, 90);
    ctx.restore();
  } else if (!hugging) {
    // Catchlights respond to the pointer. The eyelids stay on the face.
    ctx.fillStyle = '#ffffffdc';
    for (const [x,y] of [[478,264],[565,248]]) {
      ctx.beginPath();
      ctx.arc(x + viewer.gazeX*6, y - viewer.gazeY*5, 3.3, 0, 2*Math.PI);
      ctx.fill();
    }
  }
  const mouth = Math.min(1, (w.aa || 0) + (w.ou || 0) + (w.oh || 0) + (w.ih || 0) + (w.ee || 0));
  if (mouth > .06 || w.surprised > .4) {
    const h = 19 + Math.max(mouth, w.surprised || 0)*17;
    ctx.drawImage(wave, 511, 298, 51, 33, 511, 312-h/2, 51, h);
  } else if (hugging || waving) {
    ctx.drawImage(idle, 511, 298, 51, 33, 511, 298, 51, 33);
  }
  if (!hugging && (w.sad > .35 || w.angry > .35)) {
    ctx.strokeStyle = '#403057';
    ctx.lineWidth = 4;
    const tilt = w.angry > .35 ? 9 : -7;
    ctx.beginPath();
    ctx.moveTo(448, 235-tilt); ctx.lineTo(490, 226+tilt);
    ctx.moveTo(550, 216+tilt); ctx.lineTo(589, 204-tilt);
    ctx.stroke();
  }
}

export function drawSeat(viewer, t, cues) {
  const {ctx, logicalWidth:w, logicalHeight:h, seatArt} = viewer;
  const u = (performance.now() - (cues?.waveStartedAt ?? -Infinity)) / 1600;
  const waving = u >= 0 && u < 1;
  const hugging = !waving && viewer.hug > 0;
  const art = seatArt[waving ? 2 : hugging ? 1 : 0];
  const scale = Math.min(w/1090, h*(SEAT_RATIO-.021)/edge, h*(.97-SEAT_RATIO)/(1536-edge));
  ctx.save();
  ctx.translate(w*.5, h*SEAT_RATIO);
  ctx.scale(scale, scale);
  ctx.translate(-512, -edge);
  const {a,d,e,f} = ctx.getTransform();
  viewer.headBounds = {
    x:(e+a*519)/viewer.surface.width, y:(f+d*217)/viewer.surface.height,
    rx:a*224/viewer.surface.width, ry:d*190/viewer.surface.height,
  };
  ctx.save();
  ctx.translate(488,edge+4);
  ctx.scale(342,24);
  const shadow = ctx.createRadialGradient(0,0,0,0,0,1);
  shadow.addColorStop(0,'rgba(15,17,54,.56)');
  shadow.addColorStop(1,'rgba(15,17,54,0)');
  ctx.fillStyle=shadow;
  ctx.fillRect(-1,-1,2,2);
  ctx.restore();
  // Keep the torso, hands, knees and lace together. Only the unsupported
  // limbs pivot, and their phase offsets keep the tail and shoes independent.
  ctx.imageSmoothingQuality = 'low';
  ctx.drawImage(bodyLayer(viewer, art, waving, a),0,0,1024,1536);
  const impulse = Math.sin(Math.PI*viewer.bounce/.58);
  joint(ctx, art, tail, 89,1060, .049*Math.sin(1.58*t) - .025*impulse, [0,1055,423,481]);
  joint(ctx, art, legs, 745,1193, .031*Math.sin(2.53*t) + .014*Math.sin(1.1*t) + .043*impulse, [630,1190,315,346]);
  if (waving) joint(ctx, art, palm, 274,402, .102*Math.sin(23*u) - .07, [175,238,152,190]);
  expression(viewer,t,hugging,waving);
  ctx.restore();
}
