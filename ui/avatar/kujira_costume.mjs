// Original costume extension for Kujira (CC BY-NC-SA 4.0). Units are
// thousandths of the standing height, with the centre of the neck at x=0.
const ink = '#1d203e', gold = '#d6b299';
import { shape, ramp, oval } from './illustration.mjs';

// A tapered curl under each ear joins Mini's larger crown to the original
// shoulder locks. These sit behind the collar even when the arm is raised.
export function drawMiniLocks(ctx) {
  for (const side of [-1,1]) {
    ctx.save();
    ctx.translate(516,0); ctx.scale(side,1);
    shape(ctx,'M152 422 Q279 328 344 476 C371 538 413 545 414 608 Q403 579 371 571 C403 645 340 692 304 744 Q324 697 306 652 Q279 596 219 617 Q173 572 152 422Z',
      ramp(ctx,195,403,['#1f274e','#324378','#52649e','#354881','#637db0']),'#26335e',3);
    shape(ctx,'M286 449 C296 551 389 565 351 667 C354 606 284 573 286 449 M323 480 Q333 542 383 561 Q346 531 323 480Z',
      '#8199d079',null);
    shape(ctx,'M248 500 C269 571 349 597 325 689 M318 495 Q341 554 374 574 Q397 609 362 658',
      null,'#1b2a5a9e',3);
    shape(ctx,'M309 533 Q316 553 342 570 M360 596 Q383 625 356 659',null,'#99bfeb8f',4);
    ctx.restore();
  }
}

export function drawFluke(ctx, t, swing, seated) {
  ctx.save();
  ctx.translate(67, seated ? 521 : 556);
  ctx.scale(seated ? .84 : .89,1);
  ctx.rotate(.045 * Math.cos(t * 1.54) + .05 * swing);
  const tail = new Path2D();
  const tip = 250 + 10 * Math.sin(1.8 * t), h = (seated ? 38 : 16) * Math.sin(t * 1.73) - 18;
  tail.moveTo(-25, -75);
  tail.bezierCurveTo(45, 2, 53, 153, 174, 98);
  tail.bezierCurveTo(225, 74, tip-8, h+58, tip-5, h);
  tail.quadraticCurveTo(tip+3, h-19, tip+8, h);
  tail.bezierCurveTo(tip+15, h+96, 213, 191, 103, 171);
  tail.quadraticCurveTo(-28, 153, -66, 41);
  ctx.fillStyle = ramp(ctx, 46, 264, ['#161938','#2d3260','#3a4277','#25294f']);
  ctx.fill(tail); ctx.lineWidth = 3; ctx.strokeStyle = ink; ctx.stroke(tail);
  ctx.save(); ctx.clip(tail);
  shape(ctx,'M24 115 Q228 243 261 1 Q285 135 197 180 L75 200 Z','#bec6e4',null);
  shape(ctx,'M98 139 Q182 165 224 101','#6976aa55',null);
  ctx.restore();
  ctx.translate(tip,h);
  ctx.rotate(.16*Math.sin(t*1.83+.5));
  shape(ctx,'M0 13 C-7 -21 -72 -17 -66 -108 C-48 -80 -16 -97 0 -48 C13 -91 53 -84 63 -115 C81 -30 12 -27 6 12 Z',
    ramp(ctx,-66,60,['#292d57','#424a82','#202348','#373c74','#202344']));
  shape(ctx,'M-61 -95 Q-40 -70 -20 -62 M9 -49 Q21 -76 42 -83',null,'#889dd066',3);
  ctx.restore();
}

export function drawStocking(ctx, x, y, ankleX, ankleY, side, tilt, rear) {
  ctx.save();
  ctx.translate(x,y);
  const dx = ankleX - x, dy = ankleY - y;
  ctx.rotate(-Math.atan2(dx,dy));
  ctx.scale(1,Math.hypot(dx,dy)/239);
  shape(ctx,'M-30 -5 Q-32 57 -23 104 Q-18 150 -17 174 Q-12 213 -19 249 L18 248 Q12 214 22 176 Q39 111 32 -2Z',
    ramp(ctx,-30,32,rear ? ['#acadc5','#d8d9e7','#cfd1e8','#9b9bb4'] : ['#c8c6d9','#f6f5fc','#fff','#ddddea']),'#36344e',1.9);
  shape(ctx,'M-32 18 L30 17 L26 158 L-18 134Z','#534d7f35',null);
  ctx.restore();
  ctx.save(); ctx.translate(ankleX,ankleY);
  ctx.rotate(tilt); ctx.scale(side,1);
  shape(ctx,'M-21 -12 Q-22 -29 -15 -28 L-13 -12 Q2 -24 19 -11 L24 6 C46 24 26 46 -1 45 Q-28 43 -24 18Z',
    ramp(ctx,-25,34,['#171935','#333764','#444b82','#1c203e']));
  shape(ctx,'M-14 1 Q-12 -13 8 -7 Q21 -5 22 12 Q8 18 -14 11Z','#ececf5','#1b1e3c',1.6);
  shape(ctx,'M-23 24 Q-10 53 31 27 Q28 48 -6 45 Q-21 43 -23 24Z','#15182f');
  shape(ctx,'M-13 24 Q-6 30 11 28 Q-2 33 -13 24Z','#cdd9ff',null);
  shape(ctx,'M17 -5 l10 -4 2 10 -10 4Z',gold,'#6d5260',1);
  ctx.restore();
}

// Reusable embroidered hem. Build it once, not in the animation loop.
export function skirtArt() {
  const sheet = document.createElement('canvas');
  sheet.width = 968; sheet.height = 1040;
  const ctx = sheet.getContext('2d');
  ctx.scale(2,2); ctx.translate(242,18);
  ctx.lineJoin = ctx.lineCap = 'round';
  const skirt = 'M-68 0 Q-141 78 -202 365 Q-156 435 0 456 Q156 435 202 365 Q141 78 68 0 Z';
  const lace = ramp(ctx,-210,210,['#c5c2d9','#fff','#dad9e7','#fff','#d2d2e7','#fff']);
  for (let i=-12;i<=12;i++) {
    const a=i/12;
    ctx.save(); ctx.translate(a*193,431-75*a*a); ctx.rotate(-a*.54);
    shape(ctx,'M-9 -18 L-15 25 Q-9 31 -1 29 Q9 33 14 23 L9 -19Z',lace,'#5d5670',1.35);
    shape(ctx,'M-7 28 L-5 9 L0 23 L7 15 L4 29Z','#a3a3bf66',null);
    ctx.restore();
  }
  shape(ctx,skirt,ramp(ctx,-205,205,['#161835','#30365f','#191d3b','#42477c','#1c2148','#383d6a','#13142b']));
  shape(ctx,'M-43 54 Q-85 183 -117 418 Q0 473 117 418 Q85 183 43 54Z',
    ramp(ctx,-118,118,['#2c396b','#5369a6','#354780','#4c65a6','#314682','#566da8','#31396f']));
  ctx.save(); ctx.clip(new Path2D(skirt));
  for (let i=-10;i<=10;i++) {
    ctx.beginPath(); ctx.moveTo(i*4,123); ctx.lineTo(i*12.5,458);
    ctx.lineWidth=1; ctx.strokeStyle='#aec2ff48'; ctx.stroke();
  }
  for (const s of [-1,1]) {
    ctx.save(); ctx.scale(s,1);
    shape(ctx,'M80 27 Q133 248 153 444 L182 408 Q168 211 80 27Z','#060d2649',null);
    shape(ctx,'M55 56 Q84 147 117 414 M16 93 Q49 225 64 420',null,'#292c5159',6);
    shape(ctx,'M0 423 Q111 425 207 349 M0 430 Q112 431 206 355 M86 193 L117 419',null,gold,1.7);
    for (let i=0;i<8;i++) {
      const x=12+i*24, y=422-.00163*x*x;
      ctx.save(); ctx.translate(x,y); ctx.rotate(-x*.0034);
      const k = i % 2 ? 1 : .76;
      ctx.scale(k,k);
      shape(ctx,'M-15 -1 Q-1 -7 0 -23 Q3 -6 15 0 M0 -9 L-9 -15 M1 -12 L8 -18',null,gold,1.5);
      oval(ctx,-8,-14,2,5,gold,-.8); oval(ctx,8,-17,2,5,gold,.8);
      shape(ctx,'M0 -31 l3 6 -3 5 -3 -5Z','#ebcdb3',null);
      ctx.restore();
    }
    ctx.translate(115,390); ctx.rotate(-.28);
    shape(ctx,'M0 -3 L21 -17 Q26 -10 23 4 L8 2 L18 33 L8 27 L-1 4 L-14 31 L-20 23 L-10 0 L-23 3 L-21 -17Z','#171a35');
    shape(ctx,'M0 -3 L17 -13 L18 -1 L1 -4 L-16 -1 L-17 -12Z',gold,null);
    oval(ctx,0,-4,4,5,'#ffddb6');
    ctx.restore();
  }
  ctx.restore();
  return sheet;
}

export function apronArt() {
  const sheet = document.createElement('canvas');
  sheet.width = 500; sheet.height = 632;
  const ctx = sheet.getContext('2d');
  ctx.scale(2,2); ctx.translate(125,12);
  const cloth = ramp(ctx,-107,107,['#bebaca','#faf9ff','#e6e3ee','#fff','#e2e0ee','#fff']);
  const outer = 'M-75 1 C-131 118 -130 269 0 278 C130 269 131 118 75 1Z';
  shape(ctx, outer, cloth,'#3f3753');
  for(const s of [-1,1]){
    ctx.save(); ctx.scale(s,1);
    for (let i=0;i<13;i++) {
      const a = i * Math.PI/24;
      ctx.save(); ctx.translate(91 * Math.cos(a),107 + 150 * Math.sin(a)); ctx.rotate(a);
      shape(ctx,'M-6 -12 L16 -15 Q24 -6 20 0 L22 11 L-9 12Z','#f6f5fc','#bbb8d0',1);
      shape(ctx,'M-3 0 L18 -4 L11 1 L16 8Z','#c4c2d84a',null);
      ctx.restore();
    }
    ctx.restore();
  }
  shape(ctx,'M-62 0 C-113 93 -122 248 0 255 C122 248 113 93 62 0Z',cloth,'#afaabd',2);
  shape(ctx,'M-68 4 L0 90 L69 5 L2 70Z M-69 14 Q-58 124 -21 182 Q-30 114 -69 14Z M68 32 L31 188 L41 106Z','#ababc735',null);
  ctx.save(); ctx.translate(26,202);
  shape(ctx,'M-22 5 C-17 -19 3 -12 9 -4 Q20 5 22 -9 Q12 -9 16 -17 L24 -12 Q32 -21 30 -10 Q26 -6 25 -7 Q21 17 0 11 Q-12 5 -22 5Z','#313e76',null);
  oval(ctx,-12,0,1.4,1.5,'white');
  shape(ctx,'M-6 -15 Q-6 -25 -10 -23 M-6 -15 Q0 -25 3 -20',null,'#536098',2);
  ctx.restore();
  return sheet;
}
