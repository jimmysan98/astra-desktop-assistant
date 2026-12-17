// Kujira (上善无形, ZipZipPipe, original layers by LivLiv), CC BY-NC-SA 4.0.
// The two panels of the costume atlas contain the skirt only. All moving
// pieces are drawn around their joints, with the contact line held fixed.
import { SEAT_RATIO, LYING_RATIO } from './avatar_motion.mjs';
import { shape, ramp, oval, drawHand } from './illustration.mjs';

const ink = '#1c2048', skin = '#855a76';
const navy = ['#323865', '#484f89', '#353c74', '#212752', '#141b3e'];
export const hairClip = new Path2D('M0 0 H1024 V1300 L916 1290 Q851 1122 848 942 L765 884 L729 806 H301 L265 884 L180 960 Q167 1114 111 1281 H0Z');
const bodice = new Path2D('M402 384 H633 V555 L817 559 L823 765 L896 873 Q891 950 799 971 L713 952 L675 1098 H381 L357 979 L332 954 L223 971 Q152 930 148 880 L224 755 L209 566 L409 553Z');
export const crown = new Path2D('M5 0 H1023 V526 L748 521 L670 693 L344 689 L271 517 H5Z');
const nearLock = new Path2D('M0 500 L267 500 Q271 724 176 922 L139 1247 L1 1290Z');
const farLock = new Path2D('M742 492 L1024 492 V1299 L906 1285 Q821 1068 826 819 Z');
const chest = new Path2D('M430 439 H622 L612 589 L769 615 L765 817 Q799 933 688 982 L679 1100 H378 L361 981 Q310 881 326 768 L320 607 L422 585Z');
const puff = new Path2D('M332 585 Q371 600 390 663 L350 800 L350 937 L332 991 L213 986 L200 954 L133 892 L170 817 L215 767 L198 581Z');
const frontLocks = new Path2D('M285 393 H758 L720 548 L774 824 H276 L340 555Z');
const outerLocks = new Path2D('M0 494 L241 510 L224 748 L150 1020 L113 1260 H0Z M1024 460 L839 514 L838 679 L871 955 L924 1260 H1024Z');
const forearm = new Path2D('M222 922 Q272 883 342 928 L342 969 L309 1117 L270 1216 L207 1365 L196 1472 L0 1472 L0 1352 L106 1221 L178 1087 L206 1032Z');
// Trace the underside of the lace over the knees in the atlas, drawing the
// legs between the front hem and the violet fabric on the far side.
const insideSkirt = new Path2D('M490 1340 L490 573 L551 536 L553 491 L591 479 L590 434 L636 391 L633 361 L652 347 L661 313 L684 299 L698 280 L719 270 L754 269 L790 283 L819 301 L843 338 L852 372 L875 409 L882 451 L930 477 L967 550 L1100 680 L1100 1340Z');

function transformed(ctx,x,y,rotation,draw) {
  ctx.save();
  ctx.translate(x,y);
  ctx.rotate(rotation);
  draw();
  ctx.restore();
}

export async function loadRestArt() {
  const atlas = new Image();
  atlas.src = new URL('./assets/characters/kujira-rest.png',import.meta.url).href;
  await atlas.decode();
  return atlas;
}

function fluke(ctx,x,y,angle,scale=1) {
  transformed(ctx,x,y,angle,() => {
    ctx.scale(scale,scale);
    shape(ctx,'M-5 6 C-11 -14 -45 -7 -51 -54 Q-52 -68 -49 -74 C-25 -59 -10 -64 1 -30 C6 -57 35 -57 53 -78 C58 -42 41 -19 19 -11 Q10 -7 6 6 Z',
      ramp(ctx,-52,53,navy),ink,1.6);
    shape(ctx,'M-49 -71 Q-45 -38 -24 -28 Q-49 -35 -49 -71 M2 -29 Q18 -53 39 -57 Q15 -52 2 -17Z','#8892d356',null);
    shape(ctx,'M-49 -72 C-29 -58 -10 -62 1 -30 Q10 -52 33 -57',null,'#d7dcff9e',1.6);
    shape(ctx,'M6 3 Q9 -20 35 -25 Q11 -15 6 3','#10173c88',null);
  });
}

function seatedTail(ctx,t) {
  // Root under the back bow. The fluke lags the tip of the peduncle.
  const s = Math.sin(t*1.54);
  const x = -110 + 6*s, y = 411 + 3*Math.cos(t*1.54);
  ctx.beginPath(); ctx.moveTo(-60,243);
  ctx.bezierCurveTo(-190,275,-216,371,x-6,y+3);
  ctx.quadraticCurveTo(x+4,y+7,x+7,y-3);
  ctx.bezierCurveTo(-159,371,-146,321,-55,319);
  ctx.closePath();
  ctx.fillStyle = ramp(ctx,-181,-74,['#3b458a','#303773','#1f234b','#333967']);
  ctx.strokeStyle=ink; ctx.lineWidth=1.6; ctx.fill(); ctx.stroke();
  shape(ctx,'M-91 254 Q-171 290 -175 345 C-183 306 -142 270 -91 254Z','#e2e8ffad',null);
  shape(ctx,'M-143 390 C-193 335 -123 274 -77 257 Q-147 318 -143 390Z','#7f87d426',null);
  fluke(ctx,x,y,2.55+.09*Math.sin(t*1.54-.63),.99);
}

function raisedTail(ctx,t) {
  transformed(ctx,334,166,-.21+.085*Math.sin(1.58*t),() => {
    shape(ctx,'M-6 17 C-21 -32 -6 -52 -4 -98 L6 -98 C5 -46 45 -45 38 17Z',
      ramp(ctx,-17,37,navy),ink,1.7);
    shape(ctx,'M-1 -95 Q2 -53 23 -39 Q4 -51 -1 -95Z','#9face357',null);
    fluke(ctx,1,-95,.27+.125*Math.sin(t*1.58-.52),.84);
  });
}

function slipper(ctx,x,y,angle,far) {
  transformed(ctx,x,y,angle,() => {
    shape(ctx,'M-14 -6 Q-12 -14 -10 -15 L9 -13 Q13 -7 13 -1 C19 9 31 21 28 32 C24 42 3 39 -4 29 L-13 17 L-12 29 L-18 28 Q-21 8 -14 -6Z',
      ramp(ctx,-18,28,far ? ['#1e1c3e','#303464','#262950','#101333'] : ['#111635','#404679','#252b60','#444781']),ink,1.6);
    shape(ctx,'M-10 -14 L7 -16 Q10 -4 18 13 Q9 19 1 15 Q-7 5 -10 -14Z',
      ramp(ctx,-8,15,far ? ['#c8c3dd','#e1daed'] : ['#d8d1eb','#fffafa','#faf9ff']),'#494266',1);
    shape(ctx,'M-15 -10 Q-3 -16 12 -13 L14 -8 Q3 -11 -14 -5Z','#24264f',ink,1.1);
    shape(ctx,'M-15 -11 l5 -1 1 6 -5 1Z','#ecc18c','#644364',.9);
    shape(ctx,'M-6 24 Q10 41 28 30 Q24 42 4 36Z','#131731',null);
    shape(ctx,'M4 23 Q12 29 22 25 Q13 32 4 23Z','#e1e4ffaf',null);
    shape(ctx,'M-16 6 L-15 18 M20 18 L23 21',null,'#7075ad',1.2);
    oval(ctx,20,24,2.3,.95,'#f2edff');
  });
}

function lowerLeg(ctx, kneeX, kneeY, length, angle, far, toe) {
  // Shin and shoe have separate axes. Length remains constant during kicks.
  transformed(ctx,kneeX,kneeY,angle,() => {
    ctx.save(); ctx.scale(.98,length/190);
    shape(ctx,'M-21 2 C-19 -23 15 -19 19 0 C23 50 8 131 10 191 L-10 191 C-11 146 -24 99 -23 46Z',
      ramp(ctx,-23,19,far ? ['#aaa3c8','#d2cbe3','#e1ddec','#bcb5d5'] : ['#c9c4e0','#fffafd','#f6f3ff','#e3def2']), '#554969',1.45);
    shape(ctx,'M-21 0 Q-21 33 -20 48 C-14 35 9 42 19 24 Q19 -16 5 -13 Q-15 -17 -21 0Z','#6b609736',null);
    shape(ctx,'M-16 46 Q-13 110 -8 142 Q-8 83 -16 46Z','#fffeff59',null);
    ctx.restore();
    slipper(ctx,0,length,toe,far);
  });
}

function seatDress(ctx,atlas,t) {
  const x=-130, y=191, sx=.307, sy=.278;
  // Close the waist under the sash when the near arm leaves the lap.
  shape(ctx,'M-38 201 Q-9 207 18 200 L21 228 L-45 236Z',
    ramp(ctx,-44,18,['#101329','#343963','#202449']),'#171b37',1);
  ctx.drawImage(atlas,10,48,963,635,x+10*sx,y+48*sy,963*sx,635*sy);
  ctx.save();
  ctx.translate(x,y); ctx.scale(sx,sy);
  ctx.clip(insideSkirt);
  ctx.scale(1/sx,1/sy); ctx.translate(-x,-y);
  // The seated skirt has the same knee sockets in both formats. A small
  // phase lag lets the shoes sway together without crossing at the ankles.
  const swing = .042 + .022*Math.sin(t*.83);
  const phase = t*2.05+.19*Math.sin(.93*t);
  const far = swing*Math.sin(phase);
  const near = swing*Math.sin(phase+.52);
  lowerLeg(ctx,110,281,182,-.155+far,true,-.034+far*.4);
  lowerLeg(ctx,78,285,185,-.201+near,false,.044+near*.42);
  ctx.restore();
}

function raisedShoe(ctx,far) {
  // In profile the sole and block heel face up. The ankle stays inside
  // the strap as the shoe flexes at the end of each pendulum swing.
  shape(ctx,'M-10 4 L-11 -11 L0 -19 Q12 -18 24 -26 L32 -9 Q17 -8 10 5Z',
    ramp(ctx,-14,20,far ? ['#a59fc6','#ded9ed'] : ['#c9c1d9','#fffaff']),skin,1);
  shape(ctx,'M-15 -10 L-16 -30 L-8 -31 L-5 -20 Q3 -21 15 -32 Q27 -43 43 -38 Q55 -35 50 -28 L32 -16 L15 -11 Q1 -4 -15 -10Z',
    ramp(ctx,-12,40,['#292952','#161733','#393e70','#20244a']),ink,1.35);
  shape(ctx,'M-15 -11 Q5 -12 21 -27 C33 -37 53 -38 51 -28 Q40 -18 34 -13 C17 -13 1 -3 -10 5Z',
    ramp(ctx,-10,51,['#3b4074','#191b39','#343767','#1b1c38','#414276']),ink,1.2);
  shape(ctx,'M-5 1 Q10 -11 24 -16 L30 -11 Q17 -10 9 3 L2 6Z',far?'#d9d2e3':'#f7eafa','#433659',.85);
  shape(ctx,'M-11 -1 Q-7 3 9 3 L10 9 Q-2 10 -12 5Z','#282754','#12152d',1);
  shape(ctx,'M-11 2 L-6 3 L-6 8 L-11 6Z','#f6c787','#7b5256',.85);
  shape(ctx,'M24 -25 Q37 -36 47 -31 Q37 -32 24 -25 M-14 -26 L-10 -29 L-11 -18 Z','#9396d285',null);
  shape(ctx,'M-15 -29 L-9 -30 M22 -35 Q35 -43 45 -36',null,'#dfdfffcc',1.5);
  oval(ctx,43,-30,2.5,.9,'#faf1f2',.06);
}

function raisedFeet(ctx,t) {
  // Both knees stay on the support. The far foot moves a little later.
  const wiggle = .092+.028*Math.cos(.7*t);
  for(const far of [true,false]) {
    const wave = wiggle*Math.sin(t*2.16+(far ? .75 : 0));
    const x=far?400:387, y=far?183:189;
    transformed(ctx,x,y,(far ? .152 : .016)+wave,() => {
      ctx.save(); ctx.scale(far ? .8:.88,-.66);
      shape(ctx,'M-20 0 C-27 73 -12 132 -11 189 L10 189 Q11 130 19 94 C26 13 24 -13 12 -15 Q-16 -21 -20 0Z',
        ramp(ctx,-22,23,far?['#a39cc0','#e0d9ea','#c3bed7']:['#cec7df','#fffaff','#edeaff','#c2b9d7']),'#554969',1.6);
      shape(ctx,'M-16 35 Q-14 105 -9 116 Q-11 60 -16 35Z','#ffffff6e',null);
      ctx.restore();
      ctx.save();ctx.translate(0,-121);ctx.scale(.91,.91);
      ctx.rotate(.05+wave*.6);
      raisedShoe(ctx,far);
      ctx.restore();
    });
  }
}

// The two sleeves use the same construction at different foreshortening.
// Draw the fabric from the supported elbow to the moving wrist.
function sleeve(ctx,elbow,wrist,width=1) {
  const dx=wrist[0]-elbow[0], dy=wrist[1]-elbow[1];
  transformed(ctx,...elbow,Math.atan2(-dx,dy),() => {
    const end=Math.hypot(dx,dy);
    ctx.scale(width,1);
    ctx.save();
    ctx.scale(1,end/76);
    shape(ctx,'M-17 -5 C-15 -19 11 -21 16 -6 C20 12 11 40 14 70 Q0 76 -13 70 C-11 39 -22 10 -17 -5Z',
      ramp(ctx,-18,18,['#171735','#30345f','#343968','#222443','#141330']),ink,1.6);
    shape(ctx,'M-16 6 Q-11 21 0 23 Q-10 24 -16 19 M14 7 Q7 21 -9 31 Q12 24 14 15 M11 36 Q1 40 -7 47 Q4 43 10 44',
      '#1113306a',null);
    shape(ctx,'M-10 -4 Q-17 5 -10 12 Q-14 4 -4 -2Z M-8 24 Q-7 40 -5 45 Q-5 29 -8 24Z','#a09efa45',null);
    ctx.restore();
    ctx.translate(0,end);
    shape(ctx,'M-15 -25 Q0 -20 15 -25 L17 -8 Q0 -3 -17 -8Z',
      ramp(ctx,-17,17,navy),ink,1.4);
    shape(ctx,'M-14 -23 Q0 -18 14 -23 M-15 -11 Q0 -6 15 -11',null,'#b19884',.85);
    shape(ctx,'M0 -21 L1 -17 L6 -16 L2 -15 L0 -11 L-1 -15 L-6 -16 L-1 -17Z','#efc493',null);
    shape(ctx,'M-15 -8 Q0 -4 15 -8 L20 3 Q14 6 11 3 Q7 8 3 4 Q-2 8 -6 4 Q-9 7 -14 3 Q-20 6 -20 2Z',
      ramp(ctx,-19,19,['#aeaac6','#fff8ff','#dfd9ee','#fffaff','#c0bad6']),'#575078',1.1);
    shape(ctx,'M-13 3 L-10 -5 L-7 5 M2 5 L5 -5 L9 5 M13 3 L12 -5 L17 3','#7e799d4a',null);
  });
}

function lapHand(ctx,x,y,rotation,far) {
  transformed(ctx,x,y,rotation,() => {
    ctx.scale(.84,.85);
    shape(ctx,'M-4 -6 Q5 -8 12 -7 C22 -6 29 3 35 11 Q36 16 31 13 Q32 17 28 16 Q29 20 24 18 Q21 20 19 17 L10 11 Q8 15 1 13 L-5 9Z',
      ramp(ctx,-7,32,far?['#d19494','#f5cbc0','#fbded1']:['#e9bba8','#fff0db','#ffdfd1','#fac9b9']),skin,1.05);
    shape(ctx,'M31 13 Q27 6 20 3 M28 16 Q24 9 17 6 M24 18 Q20 12 14 9 M11 11 L6 8',null,'#ac6a74',.85);
    shape(ctx,'M0 -5 Q11 -9 22 -2 Q15 -4 8 -2Z','#fff5e5',null);
  });
}

function lapSleeve(viewer,elbow,wrist,far) {
  // Align the embroidered cuff from p01 with the wrist instead of drawing
  // two round joints on top of the puff sleeve. The far arm is foreshortened.
  const dx=wrist[0]-elbow[0], dy=wrist[1]-elbow[1], ctx=viewer.ctx;
  transformed(ctx,...elbow,Math.atan2(-dx,dy),() => {
    ctx.scale(far ? .152 : .18,Math.hypot(dx,dy)/552);
    ctx.rotate(-.354);
    ctx.translate(-285,-949);
    ctx.clip(forearm);
    viewer.part('body');
  });
}

function cheekHand(ctx,x,y,side) {
  transformed(ctx,x,y,side*.09,() => {
    ctx.scale(side,1);
    shape(ctx,'M-9 8 Q-7 3 -12 -2 Q-16 -6 -12 -8 Q-10 -9 -6 -7 Q-1 -6 3 -9 Q8 -11 7 -18 Q6 -22 9 -22 Q11 -22 12 -18 Q12 -25 16 -24 Q19 -22 18 -17 Q23 -22 22 -13 Q26 -16 24 -10 Q22 -3 12 1 L8 8Z',
      ramp(ctx,-12,24,['#ffdbcb','#fff2de','#ffe0cc','#efb4aa']),skin,1);
    shape(ctx,'M12 -18 Q14 -12 7 -7 M18 -17 Q18 -11 11 -6 M22 -13 Q20 -8 14 -4 M-12 -5 Q-7 -1 -2 -3',
      null,'#ae646e',.9);
    shape(ctx,'M-8 -1 Q1 4 11 0 Q4 6 -6 5Z','#da796e46',null);
    shape(ctx,'M14 -20 L14 -22 M9 -18 L9 -20 M20 -14 L20 -16',null,'#fff7ec',1.2);
  });
}

function greeting(t,cues) {
  const u=Math.min(1,Math.max(0,(performance.now()-(cues?.waveStartedAt ?? -Infinity))/1600));
  const lift=Math.sin(Math.min(1,5*u,5*(1-u))*Math.PI/2);
  return {lift, sweep:Math.sin(24*u)*lift};
}

function whalePlush(ctx,t,hug,bob) {
  const lift = 64 * hug;
  transformed(ctx,21,238-lift+bob,-.14+.036*Math.sin(2*t),() => {
    // The toy travels up from the lap between the two arms.
    ctx.scale(.73+.27*hug,.73+.24*hug);
    ctx.globalAlpha *= Math.min(1,hug*1.8);
    const plush=ramp(ctx,-60,58,['#2a326a','#465392','#6680cf','#4956a3']);
    shape(ctx,'M-30 17 Q-59 15 -67 -8 Q-86 -9 -84 -28 Q-71 -31 -63 -21 Q-55 -34 -45 -33 Q-39 -17 -56 -9 Q-46 2 -29 -1Z',
      plush,ink,1.7);
    shape(ctx,'M-43 11 C-35 -17 -16 -43 17 -42 C52 -41 69 -4 55 17 C42 41 6 41 -23 29 Q-53 21 -57 -4 Q-52 7 -43 11Z',
      plush,ink,1.8);
    shape(ctx,'M-34 8 Q-10 -32 8 -36 Q22 -42 40 -30 C5 -40 1 -10 -34 8Z','#adc0fa45',null);
    shape(ctx,'M-26 19 C-8 4 32 13 55 -2 C67 20 37 39 12 36 Q-15 35 -26 19Z',
      ramp(ctx,-25,52,['#a0a4ce','#e3e1fa','#fffbff','#c8c9ea']),'#393665',1.1);
    shape(ctx,'M21 12 Q36 21 46 8',null,'#4b4275',1.65);
    oval(ctx,13,-5,4.2,5.7,'#13183b');
    oval(ctx,14,-7,1.6,2,'white');
    oval(ctx,8,4,5.3,2,'#ff9bab9e');
    oval(ctx,31,-32,5,1.8,'#becbff94',.34);
    oval(ctx,40,-27,2.5,1.4,'#bbc9ff91',.53);
    shape(ctx,'M-16 5 Q-31 3 -38 19 Q-23 30 -6 12',
      ramp(ctx,-38,-9,['#303f7d','#5268ac','#586bb2']),'#252858',1.35);
    ctx.setLineDash([2,2]);
    shape(ctx,'M-24 22 Q-4 38 32 31 M-34 19 Q-30 9 -20 8',null,'#8883ae',.8);
  });
  transformed(ctx,77,101-5*Math.sin(t*2),.16,() => {
    ctx.scale(hug,hug);
    shape(ctx,'M0 11 C-24 -4 -8 -18 0 -7 C9 -18 23 -4 0 11Z','#ef758e','#fff1ea',2);
  });
}

function seatArms(viewer,bob,lift,sweep,hug,t) {
  const ctx=viewer.ctx;
  const near=[-21-39*hug-38*lift,195+bob-5*hug], far=[44,181+bob];
  // Overlapping palms lie along the slope of the apron, with both thumbs
  // toward the viewer. During a greeting the hand pivots about the elbow.
  const farWrist=[44+22*hug,232-31*hug];
  lapSleeve(viewer,far,farWrist,true);
  if(hug>.001) whalePlush(ctx,t,hug,bob);
  lapHand(ctx,farWrist[0]+2,farWrist[1]-1,.15-1.61*hug,true);
  const dx=54+31*hug, dy=43-40*hug;
  const turn=lift*(-2.74+.12*sweep);
  const wrist=[near[0]+dx*Math.cos(turn)-dy*Math.sin(turn),near[1]+dx*Math.sin(turn)+dy*Math.cos(turn)];
  // Pivot the near sleeve at the shoulder, with its cuff meeting the
  // elbow throughout the wave and the whale hug.
  const shoulder=[-31,126+bob];
  const angle=Math.atan2(shoulder[0]-near[0],near[1]-shoulder[1]);
  transformed(ctx,...shoulder,angle,() => {
    ctx.scale(.217,Math.hypot(near[0]-shoulder[0],near[1]-shoulder[1])/317);
    ctx.translate(-277,-639);
    ctx.clip(puff);
    viewer.part('body');
  });
  oval(ctx,near[0],near[1],10,9,'#222443');
  lapSleeve(viewer,near,wrist,false);
  if(lift>.02) {
    transformed(ctx,...wrist,-.86+turn+.25*sweep,() => {
      ctx.scale(.74,.84);
      drawHand(ctx,0,0,-1,0);
    });
  } else lapHand(ctx,...wrist,.065-.625*hug,false);
}

function seatShadow(ctx,x,y,rx,ry,alpha) {
  ctx.save();
  ctx.translate(x,y); ctx.scale(rx,ry);
  const g=ctx.createRadialGradient(0,0,0,0,0,1);
  g.addColorStop(0,'rgba(12,15,46,'+alpha+')');
  g.addColorStop(1,'rgba(12,15,46,0)');
  ctx.fillStyle=g; ctx.fillRect(-1,-1,2,2);
  ctx.restore();
}

// Long curls fall behind each shoulder. The original shoulders mask a strip
// in the LivLiv hair texture that becomes visible in three-quarter view.
function seatedLocks(viewer,t) {
  const ctx=viewer.ctx;
  for(const side of [-1,1]) {
    ctx.save();
    ctx.scale(side,1);
    ctx.rotate(.028*Math.sin(1.55*t+side));
    const hair=ctx.createLinearGradient(0,2,0,128);
    hair.addColorStop(0,'#263362');hair.addColorStop(.58,'#37549a');hair.addColorStop(1,'#84b2df');
    shape(ctx,'M-5 -21 Q32 -42 48 -16 C53 1 72 6 73 24 C76 47 99 52 91 82 Q90 93 84 100 Q88 90 79 83 C78 102 83 119 91 120 C81 129 67 117 69 110 Q66 119 74 134 Q59 131 58 115 Q52 127 40 120 Q47 117 45 108 L14 100Z',
      hair,'#253264',1.15);
    shape(ctx,'M39 -7 C43 23 82 28 81 58 C75 43 54 43 39 -7 M47 57 Q66 61 65 89 Q64 107 73 114 C56 108 68 81 47 57Z',
      '#8ea9df73',null);
    shape(ctx,'M34 1 C38 19 63 26 63 53 C63 80 84 88 76 111 M56 14 C82 32 75 45 87 57 Q90 60 93 69',
      null,'#18255183',1.35);
    shape(ctx,'M44 8 Q57 23 60 30 M63 68 Q66 80 74 85 Q79 89 76 106 M54 98 Q52 114 62 121',
      null,'#a5cdf080',1.45);
    ctx.restore();
  }
}

function seat(viewer,t,breath,bounce,cues) {
  const ctx=viewer.ctx;
  const {lift,sweep}=greeting(t,cues);
  const blend=Math.min(1,(4-viewer.hug)/.5,viewer.hug/.6);
  const hug=blend*blend*(3-2*blend)*(1-lift);
  const bob=breath*1.15-bounce*2.8;
  const tilt=.142+.012*breath+.012*viewer.gazeX-.024*lift;
  const chinX=1+breath*1.7+2*hug-3*lift, chinY=105+bob+4*hug;
  seatShadow(ctx,-21,366,142,12,.48);
  seatedTail(ctx,t);
  // The head turns back toward the viewer. The hair hangs behind the
  // shoulder while the far sleeve is foreshortened by the turn of the ribs.
  transformed(ctx,chinX,chinY,.064+.013*breath,() => {
    ctx.save();
    ctx.scale(.222,.194); ctx.translate(-516,-544);
    ctx.clip(outerLocks);
    viewer.part('back_hair');
    ctx.restore();
    seatedLocks(viewer,t);
    ctx.scale(.222,.194); ctx.translate(-516,-544);
    ctx.save(); ctx.clip(outerLocks); viewer.part('side_hair',2*breath); ctx.restore();
    viewer.headScale(); ctx.clip(crown); viewer.part('back_hair');
  });
  transformed(ctx,36,122+bob,-.085,() => {
    ctx.scale(-.174,.205); ctx.translate(-277,-639);
    ctx.clip(puff); viewer.part('body');
  });
  transformed(ctx,-6,218,tilt,() => {
    ctx.scale(.194,.214-bob/1100);ctx.translate(-529,-1090);
    ctx.clip(chest);
    viewer.part('body');
    viewer.part('neck_shadow');
  });
  transformed(ctx,chinX,chinY,-.075+.017*breath+.028*viewer.gazeX+.16*hug-.05*lift,() => {
    ctx.scale(.219,.199);ctx.translate(-516,-544);
    ctx.save(); viewer.headScale(); viewer.head(t,breath,.35); ctx.restore();
    ctx.clip(frontLocks);
    viewer.part('side_hair',3*breath,1.8*breath);
  });
  seatDress(ctx,viewer.restArt,t);
  seatShadow(ctx,45,247,46,8,.29*(1-hug));
  seatArms(viewer,bob,lift,sweep,hug,t);
}

function lyingArms(viewer,t,cues,chinY) {
  const ctx=viewer.ctx;
  const {lift,sweep}=greeting(t,cues);
  for(const side of [1,-1]) {
    const elbow=[119+side*24,201];
    const wrist=[119+side*18,chinY+7];
    if(side<0) {
      wrist[0]-=47*lift;
      wrist[1]+=13*lift;
    }
    sleeve(ctx,elbow,wrist,.87);
    if(side<0 && lift>.02) {
      transformed(ctx,...wrist,Math.PI-.45*lift+.28*sweep,() => {
        ctx.scale(.78,.86); drawHand(ctx,0,0,-1,0);
      });
    } else cheekHand(ctx,wrist[0],wrist[1]-6,side);
  }
}

function restingLocks(viewer,t) {
  const ctx = viewer.ctx;
  const deep=ramp(ctx,25,240,['#375087','#24355f','#223061','#23315a','#32447c','#6887c8']);
  const blue=ramp(ctx,70,6,['#2d3c70','#36558d','#6b99d1']);
  // Hair spreads out under its own weight on either side of the shoulders.
  // The little lock over the edge is free to oscillate independently.
  shape(ctx,'M79 87 C42 117 72 124 37 157 C19 172 48 176 23 194 C42 218 100 214 168 208 Q225 200 254 151 Q211 122 168 82Z',
    deep,'#1a2553',1.6);
  shape(ctx,'M82 97 C36 137 71 144 30 161 C5 172 52 197 11 204 Q51 211 51 174 Q69 181 81 143Z',blue,'#1a2553',1);
  shape(ctx,'M54 142 C74 126 65 124 78 105 C62 149 82 174 53 185 C65 170 62 153 47 159 Q52 155 54 142Z',
    ramp(ctx,49,72,['#476cb1','#314379','#1e2957']),'#25335d',1);
  shape(ctx,'M65 117 C55 149 44 154 32 159 C12 168 31 181 25 193 C37 174 6 179 10 198',
    null,'#a7c7ffad',1.7);
  shape(ctx,'M58 142 C38 173 64 158 44 202 M73 139 Q85 175 57 181 M68 114 Q72 140 55 151 M50 166 Q58 179 49 191',
    null,'#8bafe58b',1.1);
  shape(ctx,'M43 180 C17 175 -2 202 9 207 C17 214 30 207 41 201 C20 222 2 211 1 206 C-5 183 17 170 43 180Z',
    blue,'#253a68',1.3);
  shape(ctx,'M2 198 Q11 171 36 179 M9 207 Q21 213 33 204',null,'#a4ceffbb',1.1);
  transformed(ctx,51,183,.03*Math.sin(1.55*t),() => {
    shape(ctx,'M-13 -24 C-44 7 19 17 -2 38 Q-7 47 2 47 C-9 55 -17 36 -10 27 C-32 36 -35 18 -14 13 Q-26 -8 -13 -24Z',
      ramp(ctx,-21,1,['#375484','#76abd7','#4967a4']),'#273c6e',1.1);
    shape(ctx,'M-13 -15 C-18 6 9 11 -5 33 M-21 28 Q-25 20 -12 15',null,'#bee7fa99',1.3);
  });
  shape(ctx,'M161 79 Q175 106 212 105 C253 104 236 153 270 127 Q268 150 238 145 Q259 169 231 181 Q210 165 179 166Z',
    deep,'#232f5e',1.2);
  shape(ctx,'M176 84 C201 122 230 84 241 127 C243 141 274 136 276 119 C264 148 225 128 201 126 Q174 118 166 100Z',
    ramp(ctx,174,268,['#243464','#4865a7','#35528b','#6e99c6']),'#243264',1.2);
  shape(ctx,'M181 88 Q188 104 220 101 Q243 104 239 122 C244 107 250 105 264 110 C275 115 255 139 237 122',
    null,'#9bcaefbe',2);
  shape(ctx,'M167 95 C180 152 233 105 246 164 Q225 146 205 161 Q235 157 214 186 Q232 154 188 166 Q164 136 167 95Z',
    ramp(ctx,169,239,['#283766','#476cb1','#3e619e','#93b4e3']),'#293766',1.1);
  shape(ctx,'M168 103 Q191 139 216 132 Q236 138 244 154 M177 113 Q194 131 232 129',
    null,'#819bd9a6',1.3);
  // Keep the original p01 curls on the two locks that drape over the support.
  transformed(ctx,128,124,.08+.016*Math.sin(1.6*t),() => {
    ctx.scale(.222,.147); ctx.translate(-516,-542);
    ctx.clip(nearLock);
    viewer.part('back_hair');
  });
  transformed(ctx,144,157,-1.18+.019*Math.cos(1.6*t),() => {
    ctx.scale(.169,.147); ctx.translate(-516,-542);
    ctx.clip(farLock);
    viewer.part('back_hair');
  });
}

function lying(viewer,t,breath,bounce,cues) {
  const ctx=viewer.ctx;
  const nod=1.7*breath-4.5*bounce;
  const chin=129+nod;
  raisedTail(ctx,t);
  raisedFeet(ctx,t);
  restingLocks(viewer,t);
  ctx.drawImage(viewer.restArt,1172,100,962,540,176,105,248,176);
  // Three-quarter view, shoulders at the left, waist tucked beneath the
  // apron. The elbows and knees support the body on the same horizontal.
  transformed(ctx,211,166,-1.35+.012*breath,() => {
    ctx.scale(.19,.192);
    ctx.translate(-521,-1080);
    ctx.clip(bodice);
    ctx.beginPath();ctx.rect(248,560,447,542);ctx.clip();
    viewer.part('body');
  });
  shape(ctx,'M222 139 Q220 145 225 147 Q221 151 223 154 Q219 158 220 162 Q216 166 218 171 Q214 177 216 184 L207 193 Q208 170 222 139Z',
    ramp(ctx,209,224,['#aea5ca','#fff9ff','#d1c7df']),'#5f507a',.9);
  // Far sleeve rests behind the head. The near shoulder carries a puff of
  // fabric that leads into the supported forearm.
  shape(ctx,'M67 136 Q43 163 72 199 Q86 218 112 207 L131 137Z',
    ramp(ctx,61,122,navy),ink,1.6);
  shape(ctx,'M139 138 Q157 116 180 125 Q193 135 188 158 Q195 177 155 209 Q135 217 127 196Z',
    ramp(ctx,133,190,navy),ink,1.7);
  shape(ctx,'M152 135 Q165 115 176 126 Q184 132 183 143 Q166 133 152 148Z',
    ramp(ctx,152,184,['#dfa89f','#ffe6d7','#ffddcc']),skin,1.2);
  shape(ctx,'M181 131 Q188 132 185 138 L190 143 L184 147 L180 143 L174 145 L168 140 Q162 143 159 138 L153 137 L157 133 L166 136 L171 133Z',
    '#f0eaf9','#7a6a93',1);
  shape(ctx,'M188 162 Q184 171 157 177 Q171 172 175 159 Q179 169 188 162Z','#13173772',null);
  shape(ctx,'M174 118 Q191 112 194 123 L200 128 Q193 132 198 139 Q205 145 201 154 L207 160 L198 165 Q187 153 183 137 Q184 126 174 125Z',
    ramp(ctx,184,202,['#e3dbef','#fffafe','#b6afd4']),'#595174',1);
  ctx.save();
  ctx.translate(119,chin);
  ctx.rotate(.072+.012*Math.sin(t*1.33));
  if(viewer.mini) ctx.scale(.312,.31);
  else ctx.scale(.245,.241);
  ctx.translate(-516,-542);
  ctx.save();
  ctx.clip(crown);
  viewer.part('back_hair',viewer.mini ? 0 : -viewer.gazeX*5);
  ctx.restore();
  viewer.head(t,breath,.38);
  ctx.save();
  ctx.beginPath();ctx.rect(282,380,463,423);ctx.clip();
  viewer.part('side_hair',breath*4,breath*2);
  ctx.restore();
  ctx.restore();
  lyingArms(viewer,t,cues,chin);
}

export function renderKujiraRest(viewer,t,cues) {
  const {ctx,logicalWidth:w,logicalHeight:h,pose}=viewer;
  const prone=pose==='lying';
  const line=prone?LYING_RATIO:SEAT_RATIO;
  const edge=prone?214:365;
  // Keep elbows and seat on the same ledge. Extra headroom is taken
  // above the pivot, never by lowering the supporting points.
  const above=edge+(viewer.mini ? (prone?43:33) : 0);
  const scale=Math.min(w/(prone?496:392), h*(line-.036)/above, h*(.968-line)/(prone?68:157));
  const originX=w*.5-(prone?232:0)*scale, originY=h*line-edge*scale;
  ctx.save();
  ctx.translate(originX,originY);
  ctx.scale(scale,scale);
  const bounce=Math.sin(Math.PI*viewer.bounce/.58);
  (prone ? lying : seat)(viewer,t,Math.sin(1.71*t),bounce,cues);
  ctx.restore();
}
