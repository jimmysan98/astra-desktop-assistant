/**
 * Lightweight 2.5D layered parallax avatar renderer for Astra Desktop Assistant.
 * Uses a dedicated transparent Canvas 2D surface so switching 3D <-> 2.5D never
 * conflicts with WebGL contexts, and shares the exact viewer contract (vrm, lookAtTarget,
 * setPose, resize, render, dispose, kind, feetRatio).
 */

import { SEAT_RATIO, renderScale } from './avatar_motion.mjs';
import { validateImageBuffer } from './avatar_validator.mjs';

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
      meta: { name: 'Портрет 2.5D', title: 'Портрет 2.5D', kind: '2.5d' },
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
      this.vrm.meta = { name: 'Портрет 2.5D', title: 'Портрет 2.5D', kind: '2.5d', customImage: false };
    }

    if (!this.surface) {
      const surface = document.createElement('canvas');
      surface.className = 'portrait25d-canvas';
      surface.setAttribute('aria-label', 'Портрет 2.5D');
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
