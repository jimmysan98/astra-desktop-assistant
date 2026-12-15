/**
 * Lightweight 2.5D layered parallax avatar renderer for Astra Desktop Assistant.
 * Uses a dedicated transparent Canvas 2D surface so switching 3D <-> 2.5D <-> 2D never
 * conflicts with WebGL contexts, and shares the exact viewer contract (vrm, lookAtTarget,
 * setPose, resize, render, dispose, kind, feetRatio).
 */

import { SEAT_RATIO, renderScale } from './avatar_motion.mjs';
import { validateImageBuffer } from './avatar_validator.mjs';
import { shape } from './illustration.mjs';

const clamp = (value, min = 0, max = 1) => Math.max(min, Math.min(max, value));
const lerp = (a, b, t) => a + (b - a) * t;

function drawStar(ctx, cx, cy, r) {
  ctx.beginPath();
  ctx.moveTo(cx, cy - r);
  ctx.quadraticCurveTo(cx + r * 0.14, cy - r * 0.14, cx + r, cy);
  ctx.quadraticCurveTo(cx + r * 0.14, cy + r * 0.14, cx, cy + r);
  ctx.quadraticCurveTo(cx - r * 0.14, cy + r * 0.14, cx - r, cy);
  ctx.quadraticCurveTo(cx - r * 0.14, cy - r * 0.14, cx, cy - r);
  ctx.closePath();
}

async function decodeLocalBitmap(bytes, mime) {
  const blob = new Blob([bytes], { type: mime });
  if (typeof createImageBitmap === 'function') {
    try {
      return await createImageBitmap(blob);
    } catch (cause) {
      throw new Error('Не удалось декодировать изображение 2.5D аватара.', { cause });
    }
  }
  return await new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      resolve(img);
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error('Не удалось декодировать изображение 2.5D аватара.'));
    };
    img.src = url;
  });
}

export class Portrait25DViewer {
  constructor(canvas, options = {}) {
    this.canvas = canvas;
    this.options = Object.assign({ maxPixelRatio: 2 }, options);
    this.kind = '2.5d';
    this.pose = 'standing';
    this.feetRatio = 0.97;
    this.weights = Object.create(null);
    this.targetX = 0;
    this.targetY = 0;
    this.gazeX = 0;
    this.gazeY = 0;
    this.elapsed = 0;
    this.surface = null;
    this.ctx = null;
    this.customBitmap = null;
    this.customName = '';
    this.isLoaded = false;

    this.lookAtTarget = {
      position: {
        set: (x, y) => {
          this.targetX = clamp((Number(x) || 0) / 0.85, -1, 1);
          this.targetY = clamp(((Number(y) || 1.35) - 1.35) / 0.45, -1, 1);
        },
      },
    };

    this.vrm = {
      meta: { name: 'Астра 2.5D', title: 'Астра 2.5D', kind: '2.5d' },
      expressionManager: {
        getExpression: () => null,
        setValue: (name, weight) => {
          this.weights[name] = Number.isFinite(weight) ? clamp(weight, 0, 1) : 0;
        },
        getValue: (name) => this.weights[name] || 0,
      },
    };

    this.onResize = () => this.resize();
  }

  async loadModel(source = null) {
    if (source) {
      let rawBuffer;
      if (source instanceof ArrayBuffer || ArrayBuffer.isView(source)) {
        rawBuffer = source;
      } else if (typeof Blob !== 'undefined' && source instanceof Blob) {
        rawBuffer = await source.arrayBuffer();
        if (typeof source.name === 'string' && source.name) {
          this.customName = source.name.replace(/\.[^.]+$/, '').slice(0, 60);
        }
      } else {
        throw new Error('Для 2.5D режима требуется локальный файл изображения PNG, JPEG или WebP.');
      }
      const { mime } = validateImageBuffer(rawBuffer);
      const bitmap = await decodeLocalBitmap(rawBuffer, mime);
      this.customBitmap?.close?.();
      this.customBitmap = bitmap;
      const title = this.customName || 'Портрет 2.5D';
      this.vrm.meta = { name: title, title, kind: '2.5d', customImage: true };
    } else {
      this.customBitmap?.close?.();
      this.customBitmap = null;
      this.vrm.meta = { name: 'Астра 2.5D', title: 'Астра 2.5D', kind: '2.5d', customImage: false };
    }

    if (!this.surface) {
      const surface = document.createElement('canvas');
      surface.className = 'portrait25d-canvas';
      surface.setAttribute('aria-label', '2.5D аватар Астры');
      surface.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none;background:transparent';
      this.previousVisibility = this.canvas.style.visibility;
      this.canvas.parentElement?.append(surface);
      this.canvas.style.visibility = 'hidden';
      this.surface = surface;
      this.ctx = surface.getContext('2d');
      window.addEventListener('resize', this.onResize);
    }

    this.isLoaded = true;
    this.resize();
    return this.vrm;
  }

  setPose(name) {
    this.pose = name === 'sitting' ? 'sitting' : 'standing';
    this.resize();
  }

  resize() {
    this.feetRatio = this.pose === 'sitting' ? SEAT_RATIO : 0.97;
    if (!this.surface) return;
    const width = this.surface.clientWidth || this.canvas.clientWidth || 320;
    const height = this.surface.clientHeight || this.canvas.clientHeight || 420;
    const dpr = renderScale(width, height, this.options.maxPixelRatio);
    const nextW = Math.max(1, Math.round(width * dpr));
    const nextH = Math.max(1, Math.round(height * dpr));
    if (this.surface.width !== nextW || this.surface.height !== nextH) {
      this.surface.width = nextW;
      this.surface.height = nextH;
    }
    this.logicalWidth = width;
    this.logicalHeight = height;
    this.pixelRatio = dpr;
  }

  render(deltaTime, cues) {
    if (!this.ctx || !this.surface) return;
    const dt = clamp(Number.isFinite(deltaTime) ? deltaTime : 1 / 60, 0, 0.1);
    this.elapsed += dt;
    const smooth = 1 - Math.exp(-10 * dt);
    this.gazeX = lerp(this.gazeX, this.targetX, smooth);
    this.gazeY = lerp(this.gazeY, this.targetY, smooth);

    const ctx = this.ctx;
    const width = this.logicalWidth || this.surface.clientWidth || 320;
    const height = this.logicalHeight || this.surface.clientHeight || 420;
    const dpr = this.pixelRatio || 1;

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    if (this.customBitmap) {
      this._renderCustomPortrait(ctx, width, height, cues);
    } else {
      this._renderLayeredAstra(ctx, width, height, cues);
    }
  }

  _waveBlend(cues) {
    const start = cues?.waveStartedAt ?? -Infinity;
    if (!Number.isFinite(start)) return { u: 0, blend: 0 };
    const u = clamp((performance.now() - start) / 1600, 0, 1);
    const a = clamp(Math.min(u, 1 - u) * 5, 0, 1);
    return { u, blend: a * a * (3 - 2 * a) };
  }

  _renderCustomPortrait(ctx, width, height, cues) {
    const t = this.elapsed;
    const gx = this.gazeX;
    const gy = this.gazeY;
    const breath = Math.sin(t * 1.7);
    const sway = Math.sin(t * 0.85);
    const { happy = 0, sad = 0, angry = 0, surprised = 0, aa = 0, ee = 0, ih = 0, oh = 0, ou = 0 } = this.weights;
    const speech = clamp(aa + oh * 0.85 + ee * 0.55 + ih * 0.5 + ou * 0.6);
    const { u: waveU, blend: waveBlend } = this._waveBlend(cues);

    const availH = height * (this.pose === 'sitting' ? SEAT_RATIO : 0.94);
    const cardW = Math.min(width * 0.84, availH * 0.78);
    const cardH = Math.min(availH * 0.92, cardW * 1.24);
    const cx = width * 0.5;
    const cy = availH - cardH * 0.5 - 6;

    // Back parallax aura layer (depth -0.8)
    ctx.save();
    ctx.translate(cx - gx * 14, cy + gy * 10 - breath * 2);
    const auraColor = angry > 0.2 ? 'rgba(242, 130, 145, 0.34)'
      : happy > 0.2 ? 'rgba(137, 226, 194, 0.34)'
      : surprised > 0.2 ? 'rgba(245, 206, 128, 0.34)'
      : sad > 0.2 ? 'rgba(128, 170, 232, 0.32)'
      : 'rgba(165, 138, 255, 0.28)';
    const aura = ctx.createRadialGradient(0, 0, cardW * 0.14, 0, 0, cardW * 0.72);
    aura.addColorStop(0, auraColor);
    aura.addColorStop(1, 'rgba(0, 0, 0, 0)');
    ctx.fillStyle = aura;
    ctx.beginPath();
    ctx.arc(0, 0, cardW * 0.72, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();

    // Mid portrait layer with 2.5D tilt, scale breathing and cursor parallax
    ctx.save();
    ctx.translate(cx + gx * 9, cy - gy * 7 - breath * 3.2 + sad * 5);
    ctx.rotate((gx * 0.045 + sway * 0.014) - happy * 0.03 + sad * 0.025);
    const scaleX = 1 - Math.abs(gx) * 0.04;
    const scaleY = 1 + breath * 0.012 + surprised * 0.02;
    ctx.scale(scaleX, scaleY);

    const r = Math.min(cardW * 0.42, 34);
    const x = -cardW / 2;
    const y = -cardH / 2;
    ctx.beginPath();
    ctx.roundRect(x, y, cardW, cardH, [cardW * 0.48, cardW * 0.48, r, r]);
    ctx.save();
    ctx.clip();

    const bmp = this.customBitmap;
    const bmpRatio = bmp.width / Math.max(1, bmp.height);
    const boxRatio = cardW / cardH;
    let drawW = cardW;
    let drawH = cardH;
    if (bmpRatio > boxRatio) drawW = cardH * bmpRatio;
    else drawH = cardW / bmpRatio;
    ctx.drawImage(bmp, -drawW / 2 - gx * 6, -drawH / 2 + gy * 4, drawW, drawH);

    // Specular 2.5D light sheen shifting opposite to gaze
    const sheen = ctx.createLinearGradient(x - gx * 40, y, x + cardW - gx * 40, y + cardH);
    sheen.addColorStop(0, 'rgba(255, 255, 255, 0.22)');
    sheen.addColorStop(0.45, 'rgba(255, 255, 255, 0.02)');
    sheen.addColorStop(1, 'rgba(20, 18, 42, 0.18)');
    ctx.fillStyle = sheen;
    ctx.fillRect(x, y, cardW, cardH);
    ctx.restore();

    ctx.lineWidth = 2.2;
    ctx.strokeStyle = 'rgba(218, 208, 255, 0.65)';
    ctx.stroke();

    // Foreground speech-reactive mouth/voice indicator (depth +0.7)
    if (speech > 0.04) {
      const bars = 5;
      const barW = 5;
      const gap = 5;
      const totalW = bars * barW + (bars - 1) * gap;
      const baseY = cardH * 0.36;
      const profile = [0.55 + ou * 0.4, 0.7 + ee * 0.35, 1.0, 0.72 + ih * 0.35, 0.55 + oh * 0.4];
      ctx.fillStyle = 'rgba(137, 232, 255, 0.92)';
      for (let i = 0; i < bars; i++) {
        const h = 4 + speech * 16 * profile[i];
        const bx = -totalW / 2 + i * (barW + gap) + gx * 4;
        ctx.beginPath();
        ctx.roundRect(bx, baseY - h / 2, barW, h, 3);
        ctx.fill();
      }
    }

    // Wave sparkle layer
    if (waveBlend > 0.01) {
      ctx.save();
      ctx.globalAlpha = waveBlend;
      ctx.translate(cardW * 0.34, -cardH * 0.28 + Math.sin(waveU * Math.PI * 6) * 6);
      ctx.rotate(waveU * 3);
      ctx.fillStyle = '#ffe9a8';
      drawStar(ctx, 0, 0, 14);
      ctx.fill();
      ctx.restore();
    }

    ctx.restore();
  }

  _renderLayeredAstra(ctx, width, height, cues) {
    const t = this.elapsed;
    const gx = this.gazeX;
    const gy = this.gazeY;
    const breath = Math.sin(t * 1.7);
    const sway = Math.sin(t * 0.85);
    const { happy = 0, sad = 0, angry = 0, surprised = 0, aa = 0, ee = 0, ih = 0, oh = 0, ou = 0 } = this.weights;
    const blink = this.weights.blink !== undefined
      ? this.weights.blink
      : clamp(1 - Math.abs((t % 4.2) - 3.92) * 11, 0, 1);
    const openness = clamp((1 - blink) * (1 + surprised * 0.16 - happy * 0.22 - angry * 0.18 - sad * 0.12), 0.01, 1.15);
    const { u: waveU, blend: waveBlend } = this._waveBlend(cues);

    // Coordinate space: 400 x 500 anchored at bottom (or SEAT_RATIO when sitting)
    const availH = height * (this.pose === 'sitting' && !this.dressed ? SEAT_RATIO : 0.98);
    const scale = Math.min(width / 400, availH / 490);
    const ox = width * 0.5;
    const oy = availH;

    ctx.save();
    ctx.translate(ox, oy);
    ctx.scale(scale, scale);
    ctx.translate(-200, -490);

    // Depth helper for true 2.5D parallax layering
    const layer = (depth, extraX, extraY, tiltRad, pivotX, pivotY, drawFn) => {
      ctx.save();
      const px = gx * depth * 18 + extraX;
      const py = -gy * depth * 13 + extraY;
      ctx.translate(px, py);
      if (tiltRad) {
        ctx.translate(pivotX, pivotY);
        ctx.rotate(tiltRad);
        ctx.translate(-pivotX, -pivotY);
      }
      drawFn();
      ctx.restore();
    };

    // Layer -1.0: Soft ambient aura behind character
    layer(-0.9, 0, -breath * 2, 0, 200, 260, () => {
      const halo = ctx.createRadialGradient(200, 225, 25, 200, 225, 175);
      const tint = happy > 0.2 ? 'rgba(148, 226, 202, 0.28)'
        : angry > 0.2 ? 'rgba(242, 145, 162, 0.26)'
        : surprised > 0.2 ? 'rgba(245, 212, 138, 0.28)'
        : 'rgba(176, 152, 255, 0.26)';
      halo.addColorStop(0, tint);
      halo.addColorStop(1, 'rgba(0, 0, 0, 0)');
      ctx.fillStyle = halo;
      ctx.beginPath();
      ctx.arc(200, 225, 175, 0, Math.PI * 2);
      ctx.fill();
    });

    // Layer -0.75: Back hair silhouette with delayed sway
    layer(-0.75, 0, -breath * 2, sway * 0.025 + gx * 0.015, 200, 150, () => {
      const grad = ctx.createLinearGradient(200, 50, 200, 445);
      grad.addColorStop(0, '#eae6ff');
      grad.addColorStop(0.55, '#b8b0e2');
      grad.addColorStop(1, '#7f72ad');
      ctx.fillStyle = grad;
      ctx.strokeStyle = '#5c5286';
      ctx.lineWidth = 2.6;
      ctx.beginPath();
      ctx.moveTo(200, 48);
      ctx.bezierCurveTo(90, 46, 86, 175, 76, 275);
      ctx.quadraticCurveTo(68, 365, 36, 412);
      ctx.quadraticCurveTo(84, 424, 118, 405);
      ctx.quadraticCurveTo(155, 456, 200, 444);
      ctx.quadraticCurveTo(245, 456, 282, 405);
      ctx.quadraticCurveTo(316, 424, 364, 412);
      ctx.quadraticCurveTo(332, 365, 324, 275);
      ctx.bezierCurveTo(314, 175, 310, 46, 200, 48);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
    });

    // Layer -0.35: Neck, shoulders, coat, collar, central star gem
    layer(-0.35, 0, -breath * 3.5, sway * 0.012, 200, 460, () => {
      // Neck
      const neckGrad = ctx.createLinearGradient(200, 286, 200, 355);
      neckGrad.addColorStop(0, '#dba2a6');
      neckGrad.addColorStop(1, '#ffede2');
      ctx.fillStyle = neckGrad;
      ctx.beginPath();
      ctx.roundRect(177, 286, 46, 72, 16);
      ctx.fill();

      // Coat / shoulders
      const coatGrad = ctx.createLinearGradient(200, 338, 200, 495);
      coatGrad.addColorStop(0, '#5a5490');
      coatGrad.addColorStop(0.55, '#3b3768');
      coatGrad.addColorStop(1, '#211f44');
      ctx.fillStyle = coatGrad;
      ctx.strokeStyle = '#2a264d';
      ctx.lineWidth = 2.8;
      ctx.beginPath();
      ctx.moveTo(140, 344);
      ctx.quadraticCurveTo(92, 356, 76, 404);
      ctx.lineTo(64, 492);
      ctx.lineTo(336, 492);
      ctx.lineTo(324, 404);
      ctx.quadraticCurveTo(308, 356, 260, 344);
      ctx.lineTo(200, 408);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
      for (const side of [-1, 1]) {
        ctx.save(); ctx.translate(200,0); ctx.scale(side,1);
        shape(ctx,'M47 349 Q103 362 116 412 L126 469 M93 370 L26 416 L34 487',null,'#ada1e6',2);
        shape(ctx,'M62 337 Q38 356 1 397 L44 391 L82 356Z','#e0d9ff','#6e619b');
        shape(ctx,'M72 352 L46 383 L15 390',null,'#9a83da',3);
        ctx.fillStyle = '#ffdaa0';
        drawStar(ctx,84,416,8); ctx.fill();
        drawStar(ctx,94,435,4); ctx.fill();
        ctx.restore();
      }

      // Inner blouse V + sailor lapel trim
      ctx.fillStyle = '#f6f2ff';
      ctx.beginPath();
      ctx.moveTo(154, 348);
      ctx.lineTo(200, 424);
      ctx.lineTo(246, 348);
      ctx.lineTo(228, 492);
      ctx.lineTo(172, 492);
      ctx.closePath();
      ctx.fill();

      // Choker & star emblem
      ctx.fillStyle = '#39315e';
      ctx.beginPath();
      ctx.roundRect(175, 326, 50, 12, 6);
      ctx.fill();
      ctx.fillStyle = '#ffe1a8';
      drawStar(ctx, 200, 333, 8);
      ctx.fill();

      // Ribbon & crystal brooch
      shape(ctx,'M196 394 L163 457 L183 449 L194 460 L202 395 L225 457 L231 444 L247 449 L211 392Z',
        '#7965bf','#403666');
      ctx.fillStyle = '#6252a8';
      ctx.beginPath();
      ctx.moveTo(200, 392);
      ctx.lineTo(164, 372);
      ctx.lineTo(170, 412);
      ctx.closePath();
      ctx.moveTo(200, 392);
      ctx.lineTo(236, 372);
      ctx.lineTo(230, 412);
      ctx.closePath();
      ctx.fill();

      const gemGrad = ctx.createLinearGradient(200, 378, 200, 416);
      gemGrad.addColorStop(0, '#f7d8ff');
      gemGrad.addColorStop(0.5, '#b28bff');
      gemGrad.addColorStop(1, '#5d4dc2');
      ctx.fillStyle = gemGrad;
      ctx.strokeStyle = '#f0cc92';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(200, 378);
      ctx.lineTo(215, 397);
      ctx.lineTo(200, 416);
      ctx.lineTo(185, 397);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
    });

    // Head group pivot rotation for natural 2.5D head turn
    const headTilt = sway * 0.02 + gx * 0.055 - happy * 0.05 + sad * 0.04;
    const headDrop = -breath * 3 - gy * 5 + sad * 6;

    // Layer +0.05: Face silhouette & soft cheeks
    layer(0.15, 0, headDrop, headTilt, 200, 305, () => {
      const skin = ctx.createRadialGradient(200, 224, 16, 200, 224, 118);
      skin.addColorStop(0, '#fff9f1');
      skin.addColorStop(0.74, '#ffe8dc');
      skin.addColorStop(1, '#f0b1aa');
      ctx.fillStyle = skin;
      ctx.strokeStyle = '#996079';
      ctx.lineWidth = 2.4;
      ctx.beginPath();
      ctx.moveTo(116, 178);
      ctx.bezierCurveTo(112, 246, 130, 276, 158, 294);
      ctx.quadraticCurveTo(200, 322, 242, 294);
      ctx.bezierCurveTo(270, 276, 288, 246, 284, 178);
      ctx.quadraticCurveTo(260, 102, 200, 106);
      ctx.quadraticCurveTo(140, 102, 116, 178);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      // Cheek blush (intensifies with happy)
      const blushAlpha = 0.42 + happy * 0.28;
      for (const bx of [146, 254]) {
        const blush = ctx.createRadialGradient(bx, 242, 3, bx, 242, 26);
        blush.addColorStop(0, `rgba(255, 136, 158, ${blushAlpha})`);
        blush.addColorStop(1, 'rgba(255, 136, 158, 0)');
        ctx.fillStyle = blush;
        ctx.beginPath();
        ctx.ellipse(bx, 242, 26, 13, 0, 0, Math.PI * 2);
        ctx.fill();
      }
    });

    // Layer +0.42: Eyes, irises with deep gaze tracking, blinking eyelids, expressive brows
    layer(0.42, 0, headDrop, headTilt, 200, 305, () => {
      for (const [cx, sign] of [[156, 1], [244, -1]]) {
        const ey = 212;

        // Brow
        ctx.save();
        ctx.translate(cx, ey - 31 + angry * 6 - surprised * 9 - happy * 3);
        ctx.rotate(sign * (angry * 0.28 - sad * 0.24));
        ctx.strokeStyle = '#7e5f8f';
        ctx.lineWidth = 3.2;
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.moveTo(-18, 2);
        ctx.quadraticCurveTo(0, -6, 18, 1);
        ctx.stroke();
        ctx.restore();

        if (openness < 0.14) {
          // Closed/blinking eye arc
          ctx.strokeStyle = '#33254b';
          ctx.lineWidth = 3.6;
          ctx.lineCap = 'round';
          ctx.beginPath();
          ctx.moveTo(cx - 20, ey + 2);
          ctx.quadraticCurveTo(cx, ey + (happy > 0.35 ? -8 : 8), cx + 20, ey + 2);
          ctx.stroke();
          continue;
        }

        // Open eye with clipped iris parallax
        ctx.save();
        ctx.translate(cx, ey);
        ctx.scale(1, openness);

        ctx.beginPath();
        ctx.ellipse(0, 0, 22, 19, 0, 0, Math.PI * 2);
        ctx.fillStyle = '#fffdfe';
        ctx.fill();

        ctx.save();
        ctx.clip();
        const ix = gx * 7.5;
        const iy = -gy * 6;
        const iris = ctx.createLinearGradient(ix, iy - 18, ix, iy + 18);
        iris.addColorStop(0, '#272052');
        iris.addColorStop(0.45, '#6248a8');
        iris.addColorStop(0.8, '#9b74ea');
        iris.addColorStop(1, '#8beeff');
        ctx.fillStyle = iris;
        ctx.beginPath();
        ctx.ellipse(ix, iy + 1, 14.5, 17, 0, 0, Math.PI * 2);
        ctx.fill();

        // Pupil
        ctx.fillStyle = '#241944';
        ctx.beginPath();
        ctx.ellipse(ix, iy + 1, 6.2, 9.2, 0, 0, Math.PI * 2);
        ctx.fill();

        // Specular eye catchlights
        ctx.fillStyle = '#ffffff';
        ctx.beginPath();
        ctx.arc(ix - 5.5, iy - 6.5, 4.4, 0, Math.PI * 2);
        ctx.fill();
        ctx.beginPath();
        ctx.arc(ix + 5.5, iy + 6, 2.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();

        // Upper lash line
        ctx.strokeStyle = '#2d2144';
        ctx.lineWidth = 4.2;
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.moveTo(-23, -1);
        ctx.quadraticCurveTo(0, -21, 23, -1);
        ctx.stroke();

        ctx.restore();
      }

      // Nose dot
      ctx.strokeStyle = '#d6908c';
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.moveTo(199, 237);
      ctx.quadraticCurveTo(198, 241, 202, 241);
      ctx.stroke();
    });

    // Layer +0.55: Articulated 5-viseme mouth (aa, ih, ou, ee, oh) + emotions
    layer(0.55, 0, headDrop, headTilt, 200, 305, () => {
      const rounded = clamp(oh + ou + surprised, 0, 1);
      const mw = 14 + ee * 8 + ih * 5 + happy * 5 - rounded * 6;
      const mh = 22 * clamp(aa + oh * 0.84 + ou * 0.56 + ee * 0.34 + ih * 0.48 + surprised * 0.28, 0, 1);
      const smile = 6 + happy * 7 - sad * 14 - angry * 10 - rounded * 6;
      const my = 266;

      ctx.save();
      ctx.translate(200, my);
      if (mh < 2.2) {
        ctx.strokeStyle = '#a2566b';
        ctx.lineWidth = 2.4;
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.moveTo(-mw, 0);
        ctx.quadraticCurveTo(0, smile, mw, 0);
        ctx.stroke();
      } else {
        const top = smile - mh * 0.58;
        const bottom = smile + mh * 1.05;
        ctx.beginPath();
        ctx.moveTo(-mw, 0);
        ctx.quadraticCurveTo(0, top, mw, 0);
        ctx.quadraticCurveTo(0, bottom, -mw, 0);
        ctx.closePath();
        ctx.fillStyle = '#7e3458';
        ctx.fill();
        ctx.strokeStyle = '#a5596c';
        ctx.lineWidth = 2;
        ctx.stroke();

        // Inner teeth highlight & tongue
        ctx.save();
        ctx.clip();
        if (mh > 5) {
          ctx.fillStyle = '#fff9f5';
          ctx.fillRect(-mw, top - 2, mw * 2, 6);
        }
        if (mh > 8) {
          ctx.fillStyle = '#f8899c';
          ctx.beginPath();
          ctx.ellipse(0, bottom - 3, mw * 0.58, mh * 0.44, 0, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.restore();
      }
      ctx.restore();
    });

    // Layer +0.85: Front bangs, floating side locks, star crystal hairpin
    layer(0.85, 0, headDrop, headTilt + sway * 0.014, 200, 150, () => {
      const hair = ctx.createLinearGradient(200, 56, 200, 320);
      hair.addColorStop(0, '#ffffff');
      hair.addColorStop(0.55, '#efecff');
      hair.addColorStop(1, '#c8bef0');
      ctx.fillStyle = hair;
      ctx.strokeStyle = '#8b7eb2';
      ctx.lineWidth = 2.2;

      // Side locks framing face
      for (const side of [-1, 1]) {
        ctx.save();
        ctx.translate(200 + side * 88, 160);
        ctx.rotate(side * (sway * 0.025 + breath * 0.015));
        ctx.beginPath();
        ctx.moveTo(0, 0);
        ctx.quadraticCurveTo(side * 22, 90, side * 4, 198);
        ctx.quadraticCurveTo(-side * 16, 130, -side * 12, 16);
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
        ctx.restore();
      }

      // Bangs canopy
      shape(ctx,'M194 59 Q155 9 216 4 Q171 14 203 59Z',hair,'#938ac1',1.6);
      ctx.beginPath();
      ctx.moveTo(96, 188);
      ctx.quadraticCurveTo(86, 108, 148, 72);
      ctx.quadraticCurveTo(200, 48, 252, 72);
      ctx.quadraticCurveTo(314, 108, 304, 188);
      ctx.quadraticCurveTo(272, 176, 255, 147);
      ctx.quadraticCurveTo(260, 169, 265, 174);
      ctx.quadraticCurveTo(218, 166, 206, 122);
      ctx.quadraticCurveTo(206, 163, 173, 177);
      ctx.lineTo(179,153);
      ctx.quadraticCurveTo(159,177,132,179);
      ctx.lineTo(146,158);
      ctx.quadraticCurveTo(126,181,96,188);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
      shape(ctx,'M104 176 Q138 148 159 97 Q149 148 104 176 M140 171 Q168 150 187 96 Q182 148 140 171 M214 102 Q230 146 257 164 Q225 158 214 102 M244 101 Q267 143 297 174 Q271 167 244 101',
        '#d9d2f488',null);
      shape(ctx,'M117 146 Q135 84 181 71 M189 77 Q189 127 169 148 M218 72 Q250 77 270 107',
        null,'#bfb7df',1.5);
      shape(ctx,'M120 128 Q130 107 152 98 L147 106 L175 95 Q150 116 120 128 M222 90 Q265 94 282 131 L256 114 L259 121 Z',
        '#ffffffda',null);

      // Star crystal hairpin on right side
      ctx.save();
      ctx.translate(278, 138);
      ctx.rotate(0.24);
      ctx.strokeStyle = '#c89bff';
      ctx.lineWidth = 4.2;
      ctx.beginPath();
      ctx.moveTo(-20, -4);
      ctx.lineTo(18, 8);
      ctx.stroke();
      ctx.fillStyle = '#fff5cf';
      ctx.strokeStyle = '#6f569f';
      ctx.lineWidth = 1.6;
      drawStar(ctx, 0, 0, 15);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    });

    // The full-length costume has its own articulated arm.
    if (!this.dressed && waveBlend > 0.01) {
      layer(1.0, -10 * waveBlend, 180 * (1 - waveBlend), Math.sin(waveU * Math.PI * 8) * 0.22 * waveBlend, 318, 370, () => {
        ctx.fillStyle = '#403b6e';
        ctx.strokeStyle = '#2a264d';
        ctx.lineWidth = 2.4;
        ctx.beginPath();
        ctx.roundRect(292, 365, 52, 125, 22);
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = '#ffece0';
        ctx.strokeStyle = '#a7677c';
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        ctx.roundRect(296, 300, 44, 72, 18);
        ctx.fill();
        ctx.stroke();
      });
    }

    ctx.restore();
  }

  dispose() {
    window.removeEventListener('resize', this.onResize);
    this.customBitmap?.close?.();
    this.customBitmap = null;
    if (this.surface) {
      this.surface.remove();
      this.canvas.style.visibility = this.previousVisibility ?? '';
      this.surface = null;
      this.ctx = null;
    }
    this.isLoaded = false;
  }
}
