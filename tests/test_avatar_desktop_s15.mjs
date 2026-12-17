import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import test from 'node:test';
import { setTimeout as wait } from 'node:timers/promises';
import { edge, openEdge, until } from './dashboard_edge.mjs';
import { footPath, solveLeg } from '../ui/avatar/locomotion.mjs';
import { renderScale } from '../ui/avatar/avatar_motion.mjs';

test('small portraits are antialiased within the canvas budget', () => {
  assert.equal(renderScale(360,514), 2);
  assert.equal(renderScale(360,514,1.25), 1.25);
  assert.ok(renderScale(720,780)**2 * 720 * 780 <= 760001);
  assert.equal(renderScale(2100,1500), 1);
});

test('feet stay on the floor during stance and lift on the return swing', () => {
  for (let i = 0; i < 100; i++) {
    const phase = i / 100;
    const { reach, lift } = footPath(phase);
    if (phase < .56) assert.equal(lift, 0);
    const x = .2 * reach, y = .85 - .1 * lift;
    const { thigh, bend, ankle } = solveLeg(.51, .49, x, y);
    assert.ok(Math.abs(.51 * Math.sin(thigh) + .49 * Math.sin(thigh - bend) - x) < 1e-6);
    assert.ok(Math.abs(.51 * Math.cos(thigh) + .49 * Math.cos(thigh - bend) - y) < 1e-6);
    assert.ok(Math.abs(thigh - bend + ankle) < 1e-6);
  }
});

function fixture() {
  window.calls = [];
  window.pywebview = { api: {
    get_avatar: async () => ({ kind:'2.5d', model:'kujira' }),
    get_overlay_state: async () => ({anchor:'free',pose:'standing',visible:true}),
    set_avatar_anchor: async anchor => { calls.push(anchor); return {anchor}; },
    on_avatar_click: async () => calls.push('chat'),
    move_avatar: async () => { calls.push('drag'); return true; },
  } };
}

test('desktop avatars · motion, selection, interaction and cleanup', {skip:!existsSync(edge), timeout:80000}, async t => {
  const {navigate, evaluate, setViewport, shot, click, command} = await openEdge(t, fixture, process.env.ASTRA_TEST_SHOTS_DIR);
  await setViewport(360, 514);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady()'), 'desktop character');
  await evaluate("document.body.style.setProperty('background','#61779a','important')");
  const entries = [['2.5d','kujira'], ['2d','kujira']];
  if (existsSync('ui/avatar/assets/models/White_Haired_Girl.vrm')) entries.push(['3d','white-haired-girl']);
  for (const [kind, model] of entries) {
    const label = kind === '2d' ? 'kujira-mini' : model;
    await evaluate('avatarController.loadModel(' + JSON.stringify({ kind, model, pose:'walking' }) + ')');
    assert.equal(await evaluate('avatarController._lastError'), null, model + ': ' + await evaluate('avatarController._lastError'));
    assert.equal(await evaluate('avatar.getViewer().pose'), 'walking');
    assert.equal(await evaluate('avatar.getViewer().kind'), kind);
    await wait(400);
    await shot(label + '-walking');
    await evaluate("avatar.setPose('sitting')");
    await wait(170);
    assert.equal(await evaluate('avatar.getViewer().pose'), 'sitting');
    await shot(label + '-seated');
    // A local mock window behind the transparent scene, using the same seat
    // line as the native overlay. Never photograph the user's real desktop.
    await evaluate(`(() => {
      const frame = document.createElement('style');
      frame.id = 'qa-frame';
      frame.textContent = "body {background:#c5cee9 !important} " +
        "body:before {content:'';position:absolute;inset:64% 38px -40px 38px;background:linear-gradient(#e7ecfb 36px,#f7f9ff 36px 73px,#e7eaf5 73px 74px,#fff 74px);border-radius:12px 12px 0 0;box-shadow:0 6px 28px #12225938} " +
        "body:after {content:'‹  ›   ↻';font:20px Segoe UI;white-space:pre;position:absolute;top:calc(64% + 39px);left:56px;color:#7281a5} " +
        "#app-container:before {content:'−    □    ×';white-space:pre;position:absolute;top:calc(64% + 6px);right:0;color:#536487} " +
        "#canvas-container {filter:drop-shadow(-8px 9px 2px #21244832)}";
      document.head.append(frame);
      document.body.style.removeProperty('background');
    })()`);
    await setViewport(720, 514);
    await evaluate('avatarController.applyOverlayState({anchor:"window",pose:"sitting",viewport:[303/720,0,.5,1]})');
    await wait(230);
    assert.ok(await evaluate(`(() => {
      const r=document.querySelector('#canvas-container').getBoundingClientRect();
      return Math.abs(r.left-303)<1 && Math.abs(r.width-360)<1 && r.right<innerWidth;
    })()`),'whole character viewport fits above the mock window');
    await shot(label + '-window');
    await evaluate('avatarController.applyOverlayState({anchor:"free",pose:"sitting",viewport:[0,0,1,1]})');
    await evaluate("document.getElementById('qa-frame').remove();document.body.style.setProperty('background','#61779a','important')");
    await setViewport(360, 514);
    assert.equal(await evaluate('document.querySelectorAll(".avatar-outfit").length'),0);
    if (model === 'kujira') {
      assert.equal(await evaluate('document.querySelectorAll("canvas.kujira").length'), 1);
      assert.ok(await evaluate(`(() => {
        const v=avatar.getViewer(), c=v.surface;
        // Check an entire tail cycle. Both sides must keep a clear margin.
        for (let i=0; i<20; i++) {
          v.elapsed=i/5; v.render(0);
          for (const x of [0,c.width-4]) {
            if (v.ctx.getImageData(x,0,4,c.height).data.some((a,i)=>i%4===3 && a>0)) return false;
          }
        }
        return true;
      })()`), 'tail crosses the canvas edge');
    }
    if (kind !== '3d') {
      await evaluate("avatar.setPose('standing')");
      await wait(100);
      await shot(label + '-full');
      await evaluate("avatarController.interactions.react('Привет!','happy','wave')");
      await wait(340);
      await shot(label + '-wave');
      assert.equal(await evaluate('avatar.getViewer().parts?.wave?.getAttribute("visibility") || "hidden"'), 'hidden');
    }
  }
  const mouse = (type,x,y,button='left') => command('Input.dispatchMouseEvent',{type,x,y,button,clickCount:1});
  await mouse('mousePressed',165,110);
  await mouse('mouseReleased',165,110);
  assert.equal(await evaluate('document.querySelector("#reaction").hidden'), false);
  await mouse('mousePressed',165,110,'right');
  await mouse('mouseReleased',165,110,'right');
  await until(() => evaluate('!document.querySelector("#avatar-menu").hidden'), 'interaction menu');
  await shot('avatar-actions');
  await click('[data-action="walk"]');
  await until(() => evaluate("calls.includes('walk') && avatar.getPose()==='walking'"), 'walk from menu');
  await mouse('mousePressed',140,115);
  await mouse('mouseMoved',162,162);
  await mouse('mouseReleased',162,162);
  await until(() => evaluate("calls.includes('drag') && avatar.getPose()==='standing'"), 'drag');
  const rapid = await evaluate(`(async () => {
    const c=avatarController, original=c.switchCharacter, log=[];
    c.switchCharacter = function(next) { log.push(next.model); return original.call(this,next); };
    try {
      for (let i=0;i<10;i++) c.loadModel({kind:'3d', model:'white-haired-girl'});
      await c.loadModel({kind:'2.5d',model:'kujira'});
      return log;
    } finally { c.switchCharacter = original; }
  })()`);
  assert.deepEqual(rapid,['kujira']);
  await evaluate("avatar.loadCustomFile(new Blob([new Uint8Array(56)]),'3d')");
  await until(() => evaluate('!document.querySelector("#recover-model").hidden'), 'recover from broken file');
  await click('#recover-model');
  await until(() => evaluate("avatar.isReady() && avatar.getViewer().model === 'kujira'"), 'last working avatar');
  assert.equal(await evaluate('document.querySelector("#recover-model").hidden'), true);
});
