// Kujira artwork by 上善无形 and ZipZipPipe, texture layers by LivLiv.
// Full-body adaptation under CC BY-NC-SA 4.0, see assets/characters/CREDITS.md.
import { Portrait25DViewer } from './portrait25d_viewer.mjs';
import { apronArt, drawFluke, drawMiniLocks, drawStocking, skirtArt } from './kujira_costume.mjs';
import { drawHand } from './illustration.mjs';
import { crown, hairClip, loadRestArt, renderKujiraRest } from './kujira_rest.mjs';
import { drawSeat, loadSeat } from './kujira_seat.mjs';
import { footPath, TAU, validPose, WALK_HZ } from './locomotion.mjs';
import { SEAT_RATIO, LYING_RATIO } from './avatar_motion.mjs';

const root = new URL('./assets/characters/p01/', import.meta.url);
const clamp = x => Math.max(0, Math.min(1, x));
// The original body is one texture. Keep the puff sleeves with the bodice,
// overlapping the two lower sleeves so the elbow stays closed when bent.
const bodyClip = new Path2D('M382 375 L625 375 L634 556 L820 556 L821 770 L903 877 Q885 950 803 969 L707 950 L703 978 L678 1071 L682 1127 L389 1127 L389 1073 L368 991 L346 960 L228 968 Q162 930 143 879 L225 771 L212 565 L407 552Z');
// Exclude the small islands originally hidden by the lowered forearms.
const sideLocks = new Path2D('M0 375 H1024 V1250 H812 V897 H254 V1250 H0Z');
const armClip = [
  new Path2D('M232 921 Q285 892 344 931 L342 967 L320 1066 L308 1120 L265 1213 L207 1360 L201 1480 L0 1480 L0 1374 L115 1228 L180 1096 L213 1044Z'),
  new Path2D('M715 933 Q752 890 814 921 L835 1033 L872 1114 L932 1242 L1024 1374 L1024 1480 L861 1480 L856 1367 L790 1216 L749 1120 L722 990Z'),
];

export class LivLivViewer extends Portrait25DViewer {
  async loadModel() {
    await super.loadModel();
    this.mini = this.options.mini === true;
    this.kind = this.mini ? '2d' : '2.5d';
    this.surface.setAttribute('aria-label', this.mini ? 'Kujira · 2D · Мини' : 'Kujira · 2.5D');
    this.surface.classList.add('kujira');
    this.vrm.meta = { name:'Kujira', title:'Kujira', kind:this.kind };
    const response = await fetch(new URL('model.json', root));
    if (!response.ok) throw new Error('Не найдено описание Kujira.');
    const { layers } = await response.json();
    this.layers = new Map(layers.map(layer => [layer.id, layer]));
    const textures = new Set();
    for (const l of layers) {
      if (l.role === 'expr' && !['smile','sad','angry','surprised'].includes(l.expression)) continue;
      for (const path of [l.texture, l.mask, l.talk, ...(l.frames || [])]) {
        if (path && /^textures\/[a-zA-Z0-9_-]+\.webp$/.test(path)) textures.add(path);
      }
    }
    const [atlas, seatArt, decoded] = await Promise.all([loadRestArt(), loadSeat(), Promise.all([...textures].map(async path => {
      const texture = new Image();
      texture.src = new URL(path, root).href;
      await texture.decode();
      return [path, texture];
    }))]);
    this.restArt = atlas;
    this.seatArt = seatArt;
    this.textures = new Map(decoded);
    this.skirt = skirtArt();
    this.apron = apronArt();
    this.iris = document.createElement('canvas');
    this.iris.width = 150; this.iris.height = 110;
    this.irisCtx = this.iris.getContext('2d');
    this.bounce = 0;
    this.hug = 0;
    this.facing = 0;
    return this.vrm;
  }

  setPose(pose) {
    if (pose !== this.pose) {
      this.headBounds = null;
      this.hug = 0;
    }
    this.pose = validPose(pose) ? pose : 'standing';
    this.feetRatio = this.pose === 'lying' ? LYING_RATIO : this.pose === 'sitting' ? SEAT_RATIO : .97;
  }

  resize() {
    super.resize();
    if (this.pose === 'lying') this.feetRatio = LYING_RATIO;
  }

  poke(interaction) {
    this.bounce = .58;
    if (this.pose === 'sitting' && interaction === 'pet') {
      this.hug = this.hug > 0 ? Math.max(this.hug, 3.5) : 4;
    }
  }

  hitHead(x, y) {
    const b = this.headBounds;
    if (!b) return undefined;
    return ((x - b.x) / b.rx) ** 2 + ((y - b.y) / b.ry) ** 2 <= 1;
  }

  // Both hair planes and the face attach to the same neck pivot. Mini has
  // its own proportions, without enlarging the sleeves or moving the waist.
  headScale() {
    if (!this.mini) return;
    const ctx = this.ctx;
    ctx.translate(516,544);
    if (this.pose === 'sitting') ctx.scale(1.27,1.27);
    else ctx.scale(1.48,1.69);
    ctx.translate(-516,-544);
  }

  backHair(sway) {
    const ctx = this.ctx;
    ctx.save();
    ctx.translate(512,480); ctx.rotate(sway); ctx.translate(-512,-480);
    // The long curls have cutouts matching the sleeves. Keep those on the
    // body rig and enlarge only the crown, ears and headband in mini mode.
    ctx.save();
    ctx.clip(hairClip);
    if (this.mini) {
      ctx.beginPath(); ctx.rect(0,495,1024,825); ctx.clip();
    }
    this.part('back_hair',this.mini ? 0 : -this.gazeX * 8);
    ctx.restore();
    if (this.mini) {
      drawMiniLocks(ctx);
      this.headScale();
      ctx.clip(crown);
      this.part('back_hair');
    }
    ctx.restore();
  }

  portrait(t, breath, lean) {
    this.ctx.save();
    this.headScale();
    this.head(t,breath,lean);
    this.ctx.restore();
    this.ctx.save();
    this.ctx.clip(sideLocks);
    this.part('side_hair',5*Math.sin(t*2.1) + lean*4,breath*2);
    this.ctx.restore();
  }

  part(name, dx = 0, dy = 0, path) {
    const l = this.layers.get(name);
    const image = this.textures.get(path || l.texture);
    this.ctx.drawImage(image, l.x + dx, l.y + dy, l.w, l.h);
  }

  eye(side, blink) {
    const ctx = this.ctx, key = 'eye_' + side;
    const eye = this.layers.get(key);
    const iris = this.layers.get('iris_' + side);
    this.part(key + '_skin');
    if (blink > .75) { this.part(key + '_closed'); return; }
    ctx.save();
    ctx.translate(0,eye.pivot[1]); ctx.scale(1,1 - blink); ctx.translate(0,-eye.pivot[1]);
    this.part(key);
    const tile = this.irisCtx;
    tile.clearRect(0,0,150,110);
    tile.drawImage(this.textures.get(iris.texture), iris.x - eye.x + this.gazeX * iris.range[0],
      iris.y - eye.y - this.gazeY * iris.range[1], iris.w, iris.h);
    tile.globalCompositeOperation = 'destination-in';
    tile.drawImage(this.textures.get(eye.mask), 0,0,eye.w,eye.h);
    tile.globalCompositeOperation = 'source-over';
    ctx.drawImage(this.iris, eye.x, eye.y);
    ctx.restore();
  }

  head(t, breath, lean) {
    const ctx = this.ctx, w = this.weights;
    ctx.save();
    // Mini tracks the pointer with the eyes, keeping the cutout flat.
    ctx.translate(516 + (this.mini ? 0 : this.gazeX * 15), 532 + 4 * breath - (this.mini ? 0 : this.gazeY * 9));
    ctx.rotate(.02 * Math.sin(1.4 * t) - lean * .022 + this.gazeX * .036);
    ctx.translate(-516,-532);
    // Map the actual animated head into normalized surface coordinates.
    // The matrix already includes DPR, the current support and the walk bob.
    const {a,b,c,d,e,f} = ctx.getTransform();
    this.headBounds = {
      x: (a*516 + c*314 + e) / this.surface.width,
      y: (b*516 + d*314 + f) / this.surface.height,
      rx: Math.hypot(a*270,c*264) / this.surface.width,
      ry: Math.hypot(b*270,d*264) / this.surface.height,
    };
    this.part('face');
    const mouth = clamp((w.aa || 0) + (w.ou || 0) + (w.oh || 0) + (w.ih || 0) + (w.ee || 0));
    const blink = w.blink ?? clamp(1 - Math.abs(t % 4.2 - 3.77) * 10);
    const emotion = ['happy','sad','angry','surprised'].find(k => w[k] > .28) ||
      (this.pose === 'sitting' && this.hug > .55 && this.hug < 3.65 ? 'happy' : null);
    if (emotion) {
      const name = emotion === 'happy' ? 'expr_smile' : 'expr_' + emotion;
      const tex = this.layers.get(name);
      this.part(name,0,0,mouth > .2 ? tex.talk : tex.texture);
    } else {
      this.eye('L',blink);
      this.eye('R',blink);
      this.part('brows',0,-2 * breath);
      const mouthLayer = this.layers.get('mouth');
      const frame = mouth < .07 ? 0 : mouth < .3 ? 1 : w.oh > .4 ? 3 : w.ee > .4 ? 4 : 2;
      this.part('mouth',0,0,mouthLayer.frames[frame]);
    }
    this.part('front_hair', 2.6 * Math.sin(t * 2.1) + (this.mini ? 0 : this.gazeX * 3), breath * 1.5);
    ctx.restore();
  }

  arms(swing, cues) {
    const ctx = this.ctx;
    const u = clamp((performance.now() - (cues?.waveStartedAt ?? -Infinity)) / 1600);
    const wave = Math.sin(Math.min(1, 5 * u, 5 * (1-u)) * Math.PI / 2);
    for (const i of [0,1]) {
      const side = i ? 1 : -1;
      const elbow = i ? 766 : 285;
      const handX = i ? 941 : 98;
      const rest = side * swing * .09;
      const angle = i ? rest : rest * (1 - wave) + wave * (1.92 + .16 * Math.sin(u * 24));
      ctx.save();
      ctx.fillStyle = '#232544';
      ctx.beginPath();
      ctx.ellipse(elbow,934,60,43,0,0,TAU);
      ctx.fill();
      ctx.translate(elbow,949); ctx.rotate(angle); ctx.translate(-elbow,-949);
      ctx.save(); ctx.clip(armClip[i]); ctx.beginPath(); ctx.rect(0,0,1024,1480); ctx.clip();
      this.part('body');
      ctx.restore();
      ctx.translate(handX,1474);
      ctx.scale(2.55,2.68);
      drawHand(ctx,0,0,side,side * -.31 + (i ? 0 : wave * (.85 + .17 * Math.cos(u * 24))));
      ctx.restore();
    }
  }

  render(dt, cues) {
    const ctx = this.ctx;
    if (!ctx || !this.textures) return;
    dt = Math.min(.1, dt);
    const t = this.elapsed += dt;
    const walking = this.pose === 'walking';
    const phase = t * WALK_HZ, beat = TAU * phase;
    this.facing += ((walking ? this.direction : 0) - this.facing) * (1 - Math.exp(-9 * dt));
    this.gazeX += ((this.targetX * .78 + this.facing * .22) - this.gazeX) * (1 - Math.exp(-12 * dt));
    this.gazeY += (this.targetY - this.gazeY) * (1 - Math.exp(-12 * dt));
    this.bounce = Math.max(0,this.bounce - dt);
    this.hug = Math.max(0,this.hug - dt);
    const breath = Math.sin(t*1.71), swing = walking ? Math.sin(beat) : 0;
    const bob = (walking ? 6 * Math.cos(beat*2) : 0) - 10 * Math.sin(this.bounce * Math.PI / .58);
    const w = this.logicalWidth, h = this.logicalHeight, dpr = this.pixelRatio;
    ctx.setTransform(dpr,0,0,dpr,0,0); ctx.clearRect(0,0,w,h);
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.lineJoin = ctx.lineCap = 'round';
    if (this.pose === 'sitting') return drawSeat(this,t,cues);
    if (this.pose === 'lying') return renderKujiraRest(this,t,cues);
    const mini = this.mini;
    const height = mini ? 824 : 1000, waist = mini ? 455 : 390;
    const scale = Math.min(h * .935 / height, w / (mini ? 748 : 665));
    ctx.translate(w / 2 - (mini ? 8 : 48) * scale, h * .97 - height * scale); ctx.scale(scale,scale);
    ctx.save();
    if (mini) { ctx.translate(0,93); ctx.scale(.94,.81); }
    drawFluke(ctx,t,swing,false);
    ctx.restore();
    for (let i = 0; i < 2; i++) {
      const side = i ? 1 : -1, stride = footPath(phase + i * .5);
      const reach = this.facing * stride.reach;
      const x = side * (walking ? 23 : 34);
      drawStocking(ctx,x,mini ? 633 : 720,x + reach * (mini ? 78 : 93),
        height - 45 - (walking ? stride.lift * (mini ? 45 : 64) : 0),
        walking ? this.direction : side, walking ? -this.facing * stride.toe * .33 : 0, i === 0);
    }
    ctx.save();
    ctx.translate(swing * 6, bob);
    ctx.save();
    ctx.translate(0,waist-1); ctx.rotate(-swing * .029);
    if (mini) ctx.scale(.94,.62);
    ctx.drawImage(this.skirt,-242,-18,484,520);
    ctx.drawImage(this.apron,-125,-10,250,316);
    ctx.restore();
    // Anchor the waist, then animate the torso, hair and facial planes in
    // their original 1024×1536 model space. The legs stay on the floor.
    ctx.translate(0,waist); ctx.rotate(-swing * .012);
    ctx.scale(mini ? .404 : .39, (mini ? .30 : .357) + breath * .0016);
    ctx.translate(-526,-1080);
    this.backHair(.013 * Math.sin(t*1.84) + swing * .023);
    ctx.save(); ctx.clip(bodyClip); this.part('body'); ctx.restore();
    this.part('neck_shadow');
    this.part('inner_hair');
    this.arms(swing,cues);
    this.portrait(t,breath,swing);
    ctx.restore();
  }

  dispose() {
    this.textures?.clear();
    this.seatedBody = this.seatArt = this.restArt = this.skirt = this.apron = this.iris = this.irisCtx = null;
    super.dispose();
  }
}
