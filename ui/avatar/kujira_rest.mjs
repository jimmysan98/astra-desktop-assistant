// Kujira (上善无形, ZipZipPipe, original layers by LivLiv), CC BY-NC-SA 4.0.
// The two panels of the costume atlas contain the skirt only. All moving
// pieces are drawn around their joints, with the contact line held fixed.
import { LYING_RATIO } from './avatar_motion.mjs';
import { shape, ramp, oval, drawHand } from './illustration.mjs';

const ink = '#1c2048', skin = '#855a76';
const navy = ['#323865', '#484f89', '#353c74', '#212752', '#141b3e'];
export const hairClip = new Path2D('M0 0 H1024 V1300 L916 1290 Q851 1122 848 942 L765 884 L729 806 H301 L265 884 L180 960 Q167 1114 111 1281 H0Z');
const bodice = new Path2D('M402 384 H633 V555 L817 559 L823 765 L896 873 Q891 950 799 971 L713 952 L675 1098 H381 L357 979 L332 954 L223 971 Q152 930 148 880 L224 755 L209 566 L409 553Z');
export const crown = new Path2D('M5 0 H1023 V526 L748 521 L670 693 L344 689 L271 517 H5Z');
const nearLock = new Path2D('M0 500 L267 500 Q271 724 176 922 L139 1247 L1 1290Z');
const farLock = new Path2D('M742 492 L1024 492 V1299 L906 1285 Q821 1068 826 819 Z');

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


function raisedTail(ctx,t) {
  transformed(ctx,334,166,-.21+.085*Math.sin(1.58*t),() => {
    shape(ctx,'M-6 17 C-21 -32 -6 -52 -4 -98 L6 -98 C5 -46 45 -45 38 17Z',
      ramp(ctx,-17,37,navy),ink,1.7);
    shape(ctx,'M-1 -95 Q2 -53 23 -39 Q4 -51 -1 -95Z','#9face357',null);
    fluke(ctx,1,-95,.27+.125*Math.sin(t*1.58-.52),.84);
  });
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


function cheekHand(ctx,x,y,side) {
  // A relaxed palm follows the cheek. Keep the thumb below the chin and
  // stagger the fingertips over the side of the face, clear of the mouth.
  transformed(ctx,x,y,side*.04,() => {
    ctx.scale(side,1);
    shape(ctx,'M-7 5 C-7 -3 -11 -5 -12 -8 Q-13 -11 -10 -11 Q-6 -10 -4 -11 ' +
      'C0 -12 3 -16 5 -22 C6 -25 9 -25 9 -22 L8 -18 L11 -25 C12 -28 16 -27 15 -23 ' +
      'L14 -19 L17 -23 C19 -25 21 -23 20 -20 L18 -15 L21 -18 C23 -20 25 -18 23 -15 ' +
      'C20 -10 17 -7 12 -4 Q7 0 7 5Z',
      ramp(ctx,-12,23,['#f2b8ad','#ffe5d8','#fff1e6','#ffddd0','#f0b5aa']),skin,.86);
    shape(ctx,'M8 -18 Q6 -14 3 -12 M14 -19 Q12 -14 8 -11 M18 -15 Q15 -11 12 -10 M-10 -10 Q-7 -7 -3 -8',
      null,'#bf7c7a',.76);
    shape(ctx,'M-8 -6 Q0 -1 13 -5 Q5 0 6 3 L-6 3Z','#df917e55',null);
    shape(ctx,'M13 -24 L13 -25 M7 -21 L7 -22 M17 -20 L18 -21',null,'#fff9f2',1.12);
  });
}

function greeting(t,cues) {
  const u=Math.min(1,Math.max(0,(performance.now()-(cues?.waveStartedAt ?? -Infinity))/1600));
  const lift=Math.sin(Math.min(1,5*u,5*(1-u))*Math.PI/2);
  return {lift, sweep:Math.sin(24*u)*lift};
}


function lyingArms(viewer,t,cues,chinY) {
  const ctx=viewer.ctx;
  const {lift,sweep}=greeting(t,cues);
  for(const side of [1,-1]) {
    const elbow=[119+side*24,201];
    const wrist=[119+side*19+viewer.gazeX*2,chinY+6+side*1.3-viewer.gazeY*1.5];
    if(side<0) {
      wrist[0]-=47*lift;
      wrist[1]+=13*lift;
    }
    if(side<0 && lift>.02) {
      transformed(ctx,...wrist,Math.PI-.45*lift+.28*sweep,() => {
        ctx.scale(.78,.86); drawHand(ctx,0,0,-1,0);
      });
    } else cheekHand(ctx,...wrist,side);
    // The lace overlaps the wrist, including during the greeting.
    sleeve(ctx,elbow,wrist,.84);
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
  const {ctx,logicalWidth:w,logicalHeight:h}=viewer;
  const line=LYING_RATIO, edge=214;
  // Keep elbows and seat on the same ledge. Extra headroom is taken
  // above the pivot, never by lowering the supporting points.
  const above=edge+(viewer.mini ? 43 : 0);
  const scale=Math.min(w/496, h*(line-.036)/above, h*(.968-line)/68);
  const originX=w*.5-232*scale, originY=h*line-edge*scale;
  ctx.save();
  ctx.translate(originX,originY);
  ctx.scale(scale,scale);
  const bounce=Math.sin(Math.PI*viewer.bounce/.58);
  lying(viewer,t,Math.sin(1.71*t),bounce,cues);
  ctx.restore();
}
