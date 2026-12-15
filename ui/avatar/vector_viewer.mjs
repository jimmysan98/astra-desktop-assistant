import { SEAT_RATIO } from './avatar_motion.mjs';

// Original portrait. The controller owns all animation timing.
const clamp = (n, min=0) => Math.min(1, Math.max(min,n));
const star = 'M0-16Q2-3 14 0Q2 3 0 16Q-2 3-14 0Q-2-3 0-16Z';
let serial = 0;

function portrait(id) {
  const pair = fn => ['L','R'].map((side,i) =>
    `<g transform="${i?'translate(480) scale(-1 1)':'translate(0)'}">${fn(side)}</g>`).join('');
  const grad = (name,...colors) => `<linearGradient id="${id+name}" x2="0%" y2="100%">${colors.map((c,i)=>
    `<stop offset="${i/(colors.length-1)}" stop-color="#${c}"/>`).join('')}</linearGradient>`;
  const eye='M154 220C166 197 205 203 216 222Q218 256 184 254Q156 252 154 220Z';
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 560" preserveAspectRatio="xMidYMax meet" role="img" aria-label="Астра" stroke-linecap="round" stroke-linejoin="round">
  <defs>
    ${grad('hair','e5e3ff','ffffff','f0efff','cec6f0','a699d9')}
    ${grad('silk','ffffff','f8faff','d9d3f7')}
    ${grad('back','eeeaff','b0abd9','8277ab','dac5ff')}
    ${grad('iris','25204f','59449c','9871e8','87edff')}
    ${grad('neck','c97f90','f8bba8','fff2df')}
    ${grad('coat','57538b','393764','202045')}
    ${grad('gem','f7d6ff','b48aff','6050c3')}
    <radialGradient id="${id}skin" cx=".5" cy=".65" r=".57"><stop stop-color="#fff7ec"/><stop offset=".7" stop-color="#ffe6da"/><stop offset="1" stop-color="#efa9a4"/></radialGradient>
    <radialGradient id="${id}pink"><stop stop-color="#ff899d" stop-opacity=".58"/><stop offset="1" stop-color="#ff899e" stop-opacity="0"/></radialGradient>
    <clipPath id="${id}eye"><path d="${eye}"/></clipPath>
  </defs>
  <g data-p="back" fill="url(#~back)" stroke="#6c6397" stroke-width="2.6">
    <path d="M240 42C70 35 94 216 86 310Q81 405 31 453Q56 454 74 432Q66 479 34 494Q85 500 115 472Q153 532 240 501Q334 531 368 478Q410 502 452 486Q413 472 408 423Q425 445 449 448C387 392 404 273 389 176Q376 44 240 42Z"/>
    ${pair(()=>`<path fill="url(#~hair)" d="M112 209C57 298 113 405 43 456Q82 445 99 402Q91 457 56 478C154 453 113 312 151 264Z"/>
      <path fill="none" stroke="#f8f1ff" d="M87 275Q104 427 38 462M110 381Q107 473 71 489"/>`)}
  </g>
  <g data-p="body">
    <path fill="url(#~neck)" stroke="#9f677a" stroke-width="2" d="M207 308L200 371Q189 382 148 396L240 496L332 396Q291 382 280 371L273 308Z"/>
    <path fill="#3a315f" d="M201 349Q240 365 279 349L280 363Q240 380 200 363Z"/>
    <path fill="#ffe0aa" d="${star}" transform="translate(240 365) scale(.65)"/>
    <path fill="url(#~coat)" stroke="#312d55" stroke-width="3" d="M163 380Q108 389 90 427Q66 489 64 570H416Q414 489 390 427Q372 389 317 380L240 463Z"/>
    <path fill="#f6efff" d="M153 390Q203 405 240 443Q277 405 327 390L277 570H203Z"/>
    ${pair(()=>`<path fill="url(#~coat)" stroke="#28264c" stroke-width="2" d="M101 564Q99 449 132 426L178 390L237 488L230 570Z"/>
      <path fill="none" stroke="#a196e2" stroke-width="3" d="M102 470L84 551M119 488Q146 448 174 437L218 494L211 567"/>
      <path fill="url(#~silk)" stroke="#8179a9" stroke-width="2" d="M186 359Q176 407 240 451L178 437L137 395Z"/>
      <path fill="none" stroke="#a793e4" stroke-width="4" d="M149 393L183 429L221 442"/>
      <path fill="#584b9c" stroke="#3a3165" stroke-width="2" d="M238 448Q191 411 186 433Q178 470 189 481L234 465L193 533L219 522L237 538Z"/>
      <path fill="#ad8df6" d="M187 441L231 451L201 452L190 472Z"/>
      <path fill="#f8d9a5" d="${star}" transform="translate(144 487) scale(.65)"/>
      <circle cx="128" cy="503" r="2.8" fill="#f8d9a5"/>`)}
    <path fill="#eac58c" stroke="#6c548b" stroke-width="2" d="M240 427L260 454L240 482L220 454Z"/>
    <path fill="url(#~gem)" d="M240 433L254 454L240 474L226 454Z"/>
    <path fill="white" d="${star}" transform="translate(240 451) scale(.63)"/>
  </g>
  <g data-p="head">
    <path fill="url(#~hair)" stroke="#73669b" stroke-width="3" d="M238 46C190 33 122 70 99 129Q64 202 108 294L151 328L325 327Q440 212 367 106Q326 41 238 46Z"/>
    <path fill="url(#~silk)" stroke="#9488b9" stroke-width="2" d="M237 62Q203 33 242 17Q276 5 291 28Q264 12 242 35Q231 46 251 59"/>
    <path fill="url(#~skin)" stroke="#995f78" stroke-width="2.5" d="M129 173C123 253 140 287 168 307Q225 349 240 347Q255 349 312 307C340 287 357 253 351 173Q318 83 240 90Q162 83 129 173Z"/>
    <path fill="#efa6ad" opacity=".43" d="M131 211L138 253Q151 208 188 181L170 211Q211 204 230 147Q232 193 255 211L251 168Q271 193 308 204L297 182L350 234L351 148L245 78L136 141Z"/>
    ${pair(s=>`
      <ellipse cx="166" cy="268" rx="40" ry="19" fill="url(#~pink)"/>
      <path stroke="#ed95a0" stroke-width="2" d="M154 267l-3 5M161 267l-3 6M168 267l-3 6"/>
      <path data-p="${s}Brow" fill="#8c6793" d="M154 191Q177 174 207 186Q211 188 208 191Q181 181 154 191Z"/>
      <g data-p="${s}Eye">
        <path d="${eye}" fill="#fffdfd"/>
        <g clip-path="url(#~eye)">
          <g data-p="${s}Iris">
            <ellipse cx="188" cy="227" rx="23" ry="29" fill="url(#~iris)" stroke="#47336f" stroke-width="3"/>
            <ellipse cx="188" cy="225" rx="10" ry="17" fill="#2c204e"/>
            <path fill="#e7ceff" d="M169 234Q188 251 207 234Q189 265 169 234Z" opacity=".7"/>
            <circle cx="177" cy="215" r="7.2" fill="white"/>
            <circle cx="196" cy="212" r="2.6" fill="white"/>
            <path fill="white" d="${star}" transform="translate(199 236) scale(.43)"/>
            <circle cx="178" cy="241" r="2.4" fill="#d6ffff"/>
          </g>
          <path fill="#543963" opacity=".2" d="M144 229Q181 206 220 223L219 184H141Z"/>
        </g>
        <path fill="#302348" d="M217 223C202 202 173 203 160 219L158 235Q151 229 151 220L140 209Q149 212 154 211L148 201Q160 209 165 205C183 196 207 199 217 223Z"/>
        <path fill="none" stroke="#80526e" stroke-width="2.2" d="M163 246Q172 255 185 254M158 245l5-1"/>
      </g>
      <path data-p="${s}Closed" d="M153 235Q184 214 215 234M158 232l-9-3" fill="none" stroke="#39294f" stroke-width="5" opacity="0"/>`)}
    <path d="M237 266Q236 271 242 271" stroke="#dc9590" fill="none" stroke-width="2"/>
    <ellipse cx="239" cy="264" rx="3" ry="1.8" fill="white"/>
    <g transform="translate(240 294)">
      <path data-p="mouth" d="M-18 0Q0 10 18 0Q0 10-18 0Z" fill="#81365a" stroke="#a5596c" stroke-width="2.5"/>
      <path data-p="tongue" fill="#fa899b"/><path data-p="teeth" fill="#fff9f4"/>
      <path data-p="lip" d="M-5 12q5 2 10 0" stroke="#fff" fill="none" stroke-width="2.5"/>
    </g>
    ${pair(s=>`<g data-p="${s}Lock">
      <path fill="url(#~hair)" stroke="#9489ba" stroke-width="2" d="M121 125Q77 238 122 317Q153 380 119 428Q160 410 158 355Q163 382 151 405C205 340 109 295 159 150Z"/>
      <path fill="#bcb4e5" d="M110 191C99 288 179 332 138 399Q161 366 151 325Q130 253 145 199Q128 234 135 262Q109 234 110 191Z"/>
      <path fill="none" stroke="#fff" stroke-width="3" d="M106 174Q96 234 118 286M129 311Q160 368 136 402"/>
      <path stroke="#957fb9" fill="none" stroke-width="1.6" d="M125 269Q126 304 161 330Q202 362 166 389"/>
    </g>`)}
    <path fill="url(#~silk)" stroke="#998abf" stroke-width="2.3" d="M96 214Q67 132 151 72Q190 42 236 48Q330 33 375 127Q390 162 373 222Q359 184 325 169L346 211Q295 185 266 141Q271 176 298 192Q245 185 235 125Q212 187 165 197Q184 180 186 156Q159 204 119 218L127 183Z"/>
    <path fill="#d9d5f2" d="M119 189Q167 134 172 109Q158 172 119 207ZM180 188Q217 149 224 100Q230 157 180 188ZM251 80Q266 160 313 179Q267 143 251 80ZM339 110Q379 163 371 201Z"/>
    <path fill="url(#~silk)" stroke="#a798c8" stroke-width="1.8" d="M232 63Q217 103 229 153Q233 180 216 207Q247 190 250 139Q253 177 273 183Q246 142 256 103"/>
    <path fill="none" stroke="#c1bcdf" stroke-width="1.8" d="M210 70Q163 83 136 136M209 90Q207 132 186 162M269 65Q319 78 344 129M286 95Q304 160 347 180"/>
    <path fill="white" d="M128 130Q144 92 193 80L177 94L198 89L179 105L184 96L144 124L148 115ZM273 78Q311 76 337 105L310 94L312 100Z"/>
    <g transform="translate(343 156) rotate(15)">
      <path d="M-29-7L26 10M-22 7L20 18" stroke="#745596" stroke-width="8"/>
      <path d="M-29-7L26 10M-22 7L20 18" stroke="#d8afff" stroke-width="4"/>
      <path fill="url(#~gem)" stroke="#6f569f" stroke-width="1.5" d="M0-30L8-9L29-2L9 7L0 32L-9 6L-30-2L-8-9Z"/>
      <path fill="#fff8d3" d="${star}"/>
      <path fill="#ffeba3" stroke="#a68090" d="${star}" transform="translate(-31 -18) scale(.66)"/>
    </g>
  </g>
  <g data-p="wave" visibility="hidden">
    <path fill="url(#~coat)" stroke="#44355e" stroke-width="3" d="M301 548Q305 507 352 469L365 385L424 392Q444 565 356 570Z"/>
    <g data-p="palm">
      <path fill="url(#~skin)" stroke="#a7677c" stroke-width="2.4" d="M377 399L378 374Q356 356 352 336L344 323Q341 312 351 315L368 333L360 290Q359 281 368 284L381 316L379 271Q380 260 389 265L396 313L403 273Q407 265 414 272L410 320L422 295Q429 289 433 297L425 340Q422 362 409 375L407 403Z"/>
      <path fill="none" stroke="#de9995" stroke-width="2.4" d="M369 333Q388 341 386 356M398 341Q407 335 414 337"/>
    </g>
    <path fill="url(#~silk)" stroke="#69598e" stroke-width="2.5" d="M361 378L426 384L425 423L358 414Z"/>
    <path fill="#9972db" d="${star}" transform="translate(392 400)"/>
  </g>
  </svg>`.replaceAll('#~', '#'+id);
}

export class VectorViewer {
  constructor(canvas) {
    this.canvas = canvas;
    this.kind = '2d';
    this.pose = 'standing';
    this.weights = Object.create(null);
    this.x = this.y = this.t = 0;
    this.lookAtTarget = {position: {set: (x,y) => {
      this.x = clamp(x/.85, -1);
      this.y = clamp((y-1.35)/.45, -1);
    }}};
    this.vrm = {meta: {name: 'Астра', title: 'Астра'}, expressionManager: {
      getExpression: () => null,
      setValue: (name, weight) => { this.weights[name] = Number.isFinite(weight) ? clamp(weight) : 0; },
    }};
  }

  async loadModel() {
    if (this.svg) return this.vrm;
    const doc = new DOMParser().parseFromString(portrait('astra' + ++serial), 'image/svg+xml');
    if (doc.querySelector('parsererror')) throw new Error('Invalid Astra portrait');
    const svg = document.importNode(doc.documentElement, true);
    svg.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none';
    this.parts = Object.fromEntries([...svg.querySelectorAll('[data-p]')].map(n => [n.dataset.p, n]));
    this.previousVisibility = this.canvas.style.visibility;
    this.canvas.parentElement.append(svg);
    this.canvas.style.visibility = 'hidden';
    this.svg = svg;
    this.resize();
    return this.vrm;
  }

  setPose(name) {
    this.pose = name === 'sitting' ? name : 'standing';
    this.resize();
  }

  resize() {
    this.feetRatio = this.pose === 'sitting' ? SEAT_RATIO : 1;
    if (this.svg) this.svg.style.height = (100 * this.feetRatio) + '%';
  }

  render(deltaTime, cues) {
    if (!this.svg) return;
    const t = this.t += clamp(deltaTime, 0);
    const { happy = 0, sad = 0, angry = 0, surprised = 0, aa = 0, ee = 0, ih = 0, oh = 0, ou = 0 } = this.weights;
    const p = this.parts;
    const move = (name, transform) => p[name].setAttribute('transform', transform);
    const breath = Math.sin(t * 1.7), sway = Math.sin(t * .87);
    const blink = this.weights.blink ?? clamp(1 - Math.abs(t % 4.1 - 3.85) * 10);
    const openness = (1 - blink) * (1 + surprised * .15 - happy * .24 - angry * .2 - sad * .12);
    move('body', `translate(0 ${-breath * 3})`);
    move('back', `rotate(${sway * 1.5} 240 160)`);
    move('head', `translate(${this.x * 5} ${-breath * 3 - this.y * 4 + sad * 5}) rotate(${sway + this.x * 2.4 - happy * 4 + sad * 3} 240 339)`);
    for (const [side, sign] of [['L', 1], ['R', -1]]) {
      move(side + 'Lock', `rotate(${sway * sign * 1.2 + .65 * breath} 130 153)`);
      move(side + 'Iris', `translate(${this.x * sign * 7} ${-this.y * 6})`);
      move(side + 'Eye', `translate(0 232) scale(1 ${Math.max(.01, openness)}) translate(0 -232)`);
      p[side + 'Eye'].setAttribute('opacity', clamp(openness * 4));
      p[side + 'Closed'].setAttribute('opacity', clamp(1 - openness * 4));
      move(side + 'Brow', `translate(0 ${angry * 6 - surprised * 10 - happy * 4}) rotate(${angry * 21 - sad * 18} 182 189)`);
    }
    const rounded = clamp(oh + ou + surprised);
    const width = 17 + ee * 9 + ih * 5 + happy * 6 - rounded * 8;
    const height = 27 * clamp(aa + oh * .84 + ou * .55 + ee * .32 + ih * .48 + surprised * .28);
    const smile = 8 + happy * 8 - sad * 18 - angry * 13 - rounded * 8;
    const top = smile - height * .7, bottom = smile + height * 1.3;
    p.mouth.setAttribute('d', `M${-width} 0 Q0 ${top} ${width} 0 Q0 ${bottom} ${-width} 0Z`);
    p.tongue.setAttribute('d', height > 8 ? `M${-width*.55} ${bottom*.346} Q0 ${bottom*.5-height*.53} ${width*.55} ${bottom*.346} Q0 ${bottom*.64} ${-width*.55} ${bottom*.346}` : '');
    p.teeth.setAttribute('d', height > 5 ? `M${-width} 0 Q0 ${top} ${width} 0 Q0 ${top+7} ${-width} 0` : '');
    move('lip', `translate(0 ${height*.65})`);
    const u = clamp((performance.now() - (cues?.waveStartedAt ?? -Infinity)) / 1600);
    const a = clamp(Math.min(u, 1-u) * 5);
    const blend = this.dressed ? 0 : a * a * (3 - 2 * a);
    p.wave.setAttribute('visibility', blend ? 'visible' : 'hidden');
    if (blend) {
      move('wave', `translate(${-15*blend} ${310*(1-blend)}) rotate(${-4+4*Math.sin(u*12)} 370 530)`);
      move('palm', `rotate(${17*Math.sin(u*8*Math.PI)} 392 384)`);
    }
  }

  dispose() {
    if (!this.svg) return;
    this.svg.remove();
    this.canvas.style.visibility = this.previousVisibility;
    this.svg = this.parts = null;
  }
}

