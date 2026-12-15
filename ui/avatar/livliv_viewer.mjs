// Kujira, 上善无形 and ZipZipPipe. Model by LivLiv, CC BY-NC-SA 4.0.
import { Player } from '../vendor/livliv/index.js';
import { SEAT_RATIO } from './avatar_motion.mjs';

export class LivLivViewer {
  constructor(canvas) {
    this.canvas = canvas;
    this.pose = 'standing';
    this.feetRatio = .97;
    this.elapsed = this.x = this.y = 0;
    const weights = this.weights = {};
    this.lookAtTarget = { position: { set: (x, y) => {
      this.x = x / .85;
      this.y = (y - 1.35) / .45;
    } } };
    this.vrm = { meta: { name: 'Kujira' }, expressionManager: {
      getExpression: () => null,
      setValue: (name, weight) => { weights[name] = weight; },
      getValue: name => weights[name] || 0,
    } };
  }

  async loadModel() {
    this.previousVisibility = this.canvas.style.visibility;
    this.surface = document.createElement('canvas');
    this.surface.setAttribute('aria-label', 'Kujira · 2.5D');
    this.surface.style.cssText = 'position:absolute;pointer-events:none;background:transparent';
    this.canvas.parentElement.append(this.surface);
    this.canvas.style.visibility = 'hidden';
    this.player = new Player(this.surface, { autoplay: false, idle: false, followPointer: false, maxPixelRatio: 1.5 });
    await this.player.load(new URL('./assets/characters/p01/', import.meta.url).href);
    return this.vrm;
  }

  setPose(pose) {
    this.pose = pose;
    this.feetRatio = pose === 'sitting' ? SEAT_RATIO : .97;
  }

  poke() {
    const hit = this.player?.canvasToModel(this.surface.clientWidth / 2, this.surface.clientHeight * .18);
    if (hit) this.player.poke(hit.x, hit.y, .4);
  }

  resize() { this.player?.resize(); }

  render(dt) {
    const p = this.player;
    const t = this.elapsed += dt;
    const w = this.weights;
    const blink = 1 - (w.blink ?? Math.max(0, 1 - Math.abs(t % 4 - 3.8) * 10));
    const moving = this.pose === 'walking';
    const gaze = moving ? this.direction * .45 : 0;
    const face = ['happy', 'sad', 'angry', 'surprised'].find(key => w[key] > .35);
    if (face !== this.expression) {
      p.setExpression(face === 'happy' ? 'smile' : face || null);
      this.expression = face;
    }
    Object.assign(p.params, {
      angleX: this.x * 12 + gaze * 20, angleY: this.y * 10, angleZ: Math.sin(t * 1.55) * 2.2,
      eyeBallX: this.x * .75 + gaze, eyeBallY: this.y * .8, eyeLOpen: blink, eyeROpen: blink,
      breath: .5 + Math.sin(t * 1.85) * .4, bodyX: gaze * 12, bodyZ: 1.4 * Math.sin(t * (moving ? 6.78 : 1)),
      mouthOpen: Math.min(1, (w.aa || 0) + (w.oh || 0) + (w.ou || 0) + (w.ee || 0) + (w.ih || 0)),
      vowel: (w.ee || 0) + (w.ih || 0) - (w.oh || 0) - (w.ou || 0),
    });
    p.resize();
  }

  dispose() {
    this.player?.dispose({ release: true });
    this.surface?.remove();
    this.canvas.style.visibility = this.previousVisibility || '';
  }
}
