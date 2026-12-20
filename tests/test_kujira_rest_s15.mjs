import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import test from 'node:test';
import { setTimeout as wait } from 'node:timers/promises';
import { edge, openEdge, until } from './dashboard_edge.mjs';
import { anchorPose, poseForModel, seatInstead } from '../ui/avatar/locomotion.mjs';

const options = { skip: !existsSync(edge), timeout: 65000 };
function fixture() {
  window.selected = {model:'kujira', kind:'2.5d'};
  window.where = {anchor:'window',pose:'sitting',seat:'window'};
  window.transitions = [];
  window.pywebview = {api:{
    get_avatar: async () => selected,
    get_overlay_state: async () => where,
    set_avatar: async (kind,model) => (window.selected = {kind,model}),
    set_avatar_anchor: async anchor => {
      const pose = anchor.endsWith('_lie') ? 'lying' : ['window','taskbar_sit'].includes(anchor) ? 'sitting' : 'standing';
      window.transitions.push(anchor);
      return window.where={anchor,pose,seat:anchor};
    }
  }};
}

test('Rest modes keep the original support when switching models', () => {
  for (const [anchor,seat] of [['window_lie','window'],['taskbar_lie','taskbar_sit']]) {
    assert.equal(anchorPose(anchor),'lying');
    assert.equal(seatInstead(anchor),seat);
    assert.equal(poseForModel('lying','kujira'),'lying');
    assert.equal(poseForModel('lying','white-haired-girl'),anchorPose(seat));
  }
});

// Executed in the page. Compare actual alpha masks across a complete kick cycle.
function scanPose() {
  const v = avatar.getViewer(), {width:w, height:h} = v.surface;
  const lying = v.pose === 'lying', edge = Math.round(h*v.feetRatio);
  const shoes = new Set(), fins = new Set();
  // Elbow centres shift inwards with the extra space above Mini's head.
  const contact = lying ? (v.kind === '2d' ? [.28,.36] : [.25,.34]) : [.44,.52];
  for (let i=0;i<21;i++) {
    v.elapsed = i/5;
    v.render(0);
    const pixels = v.ctx.getImageData(0,0,w,h).data;
    const opaque = (x,y) => pixels[4*(y*w+x)+3] > 20;
    for (let x=0;x<w;x++) if (opaque(x,0) || opaque(x,h-1)) return 'vertical clipping at '+i;
    for (let y=0;y<h;y++) if (opaque(0,y) || opaque(w-1,y)) return 'horizontal clipping at '+i;
    for (const x of contact) {
      const px=Math.floor(x*w);
      if (![0,1,2,3].some(d=>opaque(px,edge-d))) return 'lost support at '+x+' '+i;
    }
    if (!lying) {
      // Both shoes should reach the level of the tail below the ledge.
      const bottom = (left,right) => {
        for (let y=h-1;y>edge;y--) {
          for (let x=Math.floor(left*w);x<right*w;x+=2) if (opaque(x,y)) return y;
        }
        return edge;
      };
      const fin = bottom(.08,.5), shoe = bottom(.54,.99);
      if (shoe < h*.81 || Math.abs(fin-shoe)>h*.04) return {frame:i,fin,shoe,h};
    }
    const count = (left,top,right,bottom) => {
      let total = 0;
      for(let x=Math.floor(left*w);x<right*w;x+=2) for(let y=Math.floor(top*h);y<bottom*h;y+=2) {
        if (opaque(x,y)) total++;
      }
      return total;
    };
    shoes.add(lying ? count(.76,.03,.99,.46) : count(.65,v.kind === '2d' ? .72 : .79,.93,.97));
    fins.add(lying ? count(.57,.01,.78,.34) : count(.16,.74,.43,.97));
  }
  return {shoes:shoes.size, fins:fins.size};
}

for (const kind of ['2.5d','2d']) {
test('Kujira '+kind+' · moving feet, stable contact, head hit area and rest menu',options,async t=>{
  const {navigate, evaluate, setViewport, shot, events, command, click} = await openEdge(t,fixture,process.env.ASTRA_TEST_SHOTS_DIR);
  const label = kind === '2d' ? 'kujira-mini' : 'kujira';
  async function assertMotion() {
    const scan = await evaluate('('+scanPose.toString()+')()');
    assert.ok(scan.shoes > 5 && scan.fins > 5, JSON.stringify(scan));
  }
  await setViewport(890,684);
  await navigate('avatar/avatar.html');
  await until(()=>evaluate('window.avatar?.isReady() && avatar.getViewer().model==="kujira"'),'Kujira');
  await evaluate(`avatarController.loadModel({kind:'${kind}',model:'kujira',pose:'sitting'})`);
  assert.equal(await evaluate('avatar.getViewer().vrm.meta.kind'),kind);
  await evaluate(`(() => {
    const scene=document.createElement('style');
    scene.id='scene';
    scene.textContent="body{background:radial-gradient(ellipse at 50% 110%, #5575ab,#263d70 45%,#0d1937 100%) !important;}"+
      "#app-container{width:490px; height:648px; margin-left:307px; top:5px}"+
      "body:before{content:'';position:absolute;left:40px;right:40px;top:420px;bottom:24px;background:linear-gradient(180deg,#1a2246,#151c3a 44px,#283862 45px,#242d50 46px,#162040 91px,#344572 92px,#1e2c54 93px,#172442);border:2px solid #8ba1da;border-radius:14px;box-shadow:0 12px 23px #10193a77}"+
      "body:after{content:'‹    ›      ↻';white-space:pre;position:absolute;left:70px;top:472px;color:#b5ccec;font:22px Segoe UI}"+
      "#canvas-container{filter:drop-shadow(0 0 2px #c6d4ff82) drop-shadow(-4px 7px 4px #0a0c2330)}";
    document.head.append(scene);
    avatar.getViewer().resize();
  })()`);
  await wait(200);
  assert.equal(await evaluate('avatar.getViewer().pose'),'sitting');
  await assertMotion();
  await shot(label+'-perch');
  for (const x of [505,555,505,555,505,555,505,555]) {
    await command('Input.dispatchMouseEvent',{type:'mouseMoved',x,y:109});
  }
  assert.ok(await evaluate("avatar.getViewer().hug>0 && document.getElementById('reaction').textContent==='Спасибо!'"));
  await command('Input.dispatchMouseEvent',{type:'mouseMoved',x:52,y:63});
  await wait(1710);
  await shot(label+'-whale');
  await evaluate(`(() => {
    const element=document.querySelector('#app-container');
    element.style.cssText='width:680px;height:412px;margin-left:56px;top:123px';
    avatar.setPose('lying');
    avatar.getViewer().resize();
  })()`);
  await wait(200);
  assert.equal(await evaluate('avatar.getViewer().hug'),0);
  await assertMotion();
  await shot(label+'-lying');
  assert.equal(await evaluate('avatar.getViewer().pose'),'lying');
  assert.equal(await evaluate('avatar.getViewer().feetRatio'),.72);
  const mouse = async (x,y,button='left') => {
    for (const type of ['mousePressed','mouseReleased']) {
      await command('Input.dispatchMouseEvent',{type,x,y,button,clickCount:1});
    }
  };
  await mouse(628,210);
  assert.equal(await evaluate("document.getElementById('reaction').textContent"),'Я слушаю');
  await wait(510);
  await mouse(251,284);
  assert.equal(await evaluate("document.getElementById('reaction').textContent"),'Привет!');
  await wait(460);
  await shot(label+'-lying-wave');
  await evaluate(`avatarController.applyOverlayState({pose:"sitting",anchor:"taskbar_sit",viewport:[.35,.7,.3,.3]});
    document.getElementById('app-container').style.marginLeft='0';
    avatar.getViewer().render(0);
    true`);
  assert.ok(await evaluate(`(() => {
    const v=avatar.getViewer(), b=v.headBounds;
    return v.hitHead(b.x,b.y) && !v.hitHead(.95,.88) && v.feetRatio === .64;
  })()`));
  await evaluate("document.getElementById('scene').remove();document.getElementById('app-container').removeAttribute('style')");
  await setViewport(147,210,1.25);
  for (const anchor of ['taskbar_lie','window_lie','taskbar_sit']) {
    await mouse(50,100,'right');
    await until(()=>evaluate("!document.getElementById('avatar-menu').hidden"),'right click');
    assert.ok(await evaluate(`[...document.querySelectorAll('#avatar-menu button:not([hidden])')].every(b=>{
      const r=b.getBoundingClientRect();
      return r.left>=0 && r.top>=0 && r.bottom<=innerHeight && r.right<=innerWidth && b.scrollWidth<=b.clientWidth;
    })`),'small menu fits the WebView');
    await click('[data-action="'+anchor+'"]');
    await until(()=>evaluate(`avatar.getOverlayState().anchor==='${anchor}' && avatar.getPose()==='${anchorPose(anchor)}'`),'apply '+anchor);
  }
  assert.deepEqual(await evaluate('transitions'),['taskbar_lie','window_lie','taskbar_sit']);
  // Compare visible ink, not just the bounding rectangle. A 48 px taskbar
  // used to take 36% of the scene, leaving only 133 px for the whole canvas.
  await setViewport(420,600);
  await command('Input.dispatchMouseEvent',{type:'mouseMoved',x:5,y:5});
  await evaluate(`(() => {
    const scene = document.createElement('style');
    scene.textContent = 'body {background:linear-gradient(#11151e,#202534 92%,#35364a 92%,#1b1b28 92.3%) !important}';
    document.head.append(scene);
  })()`);
  async function taskbarFigure(height, lift) {
    const width = Math.round(height*.7);
    const state = {pose:'sitting',anchor:'window',seat:'taskbar_sit',seat_lift:lift/height,
      viewport:[(420-width)/840,1-height/600,width/420,height/600]};
    await evaluate(`avatarController.applyOverlayState(${JSON.stringify(state)});true`);
    await wait(170);
    return evaluate(`(() => {
      const v=avatar.getViewer(), {width:w,height:h}=v.surface;
      const rect=v.surface.getBoundingClientRect();
      const data=v.ctx.getImageData(0,0,w,h).data;
      let top=h, bottom=0;
      for(let y=0;y<h;y++) for(let x=0;x<w;x++) if(data[(y*w+x)*4+3]>30) {
        top=Math.min(top,y); bottom=y; break;
      }
      const box=document.getElementById('app-container'), perch=getComputedStyle(box,'::before');
      return {height:(bottom-top+1)*rect.height/h, foot:rect.top+(bottom+1)*rect.height/h,
              contact:rect.top + rect.height*v.feetRatio,
              perch:perch.content !== 'none'};
    })()`);
  }
  const small = await taskbarFigure(133,0);
  const medium = await taskbarFigure(167,12);
  const large = await taskbarFigure(333,72);
  for (const size of [small,medium,large]) assert.ok(Math.abs(size.contact-552)<1,JSON.stringify(size));
  assert.ok(!medium.perch && medium.height>small.height);
  // The largest pose fits its real leg length to the bar, without a booster.
  assert.ok(large.height > 1.55*small.height && large.height > medium.height, JSON.stringify({small,large}));
  assert.ok(large.foot>590 && large.foot<600 && !large.perch && !small.perch, JSON.stringify(large));
  await shot(label+'-taskbar-250');
  await evaluate("avatarController.applyOverlayState({pose:'sitting',anchor:'window',seat:'window',viewport:[0,0,1,1]});true");
  assert.ok(await evaluate("!document.querySelector('[data-perch]') && document.getElementById('canvas-container').offsetTop===0"));
  assert.deepEqual(events.filter(e=>e.method==='Runtime.exceptionThrown').map(e=>e.params.exceptionDetails.text),[]);
});
}
