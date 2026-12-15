import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import test from 'node:test';
import { setTimeout as wait } from 'node:timers/promises';
import { edge, openEdge, until } from './dashboard_edge.mjs';
import { footPath, solveLeg } from '../ui/avatar/locomotion.mjs';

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
    get_avatar: async () => ({ kind:'2d' }),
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
  const entries = [['2d','astra-vector'],['2.5d','astra-portrait'],['2.5d','kujira'],['3d','astra-vrm']];
  if (existsSync('ui/avatar/assets/models/White_Haired_Girl.vrm')) entries.push(['3d','white-haired-girl']);
  for (const [kind, model] of entries) {
    await evaluate('avatarController.loadModel(' + JSON.stringify({ kind, model, pose:'walking' }) + ')');
    assert.equal(await evaluate('avatarController._lastError'), null, model + ': ' + await evaluate('avatarController._lastError'));
    assert.equal(await evaluate('avatar.getViewer().pose'), 'walking');
    await wait(400);
    await shot(model + '-walking');
    await evaluate("avatar.setPose('sitting')");
    await wait(170);
    assert.equal(await evaluate('avatar.getViewer().pose'), 'sitting');
    await shot(model + '-seated');
    assert.equal(await evaluate('document.querySelectorAll(".avatar-outfit").length'), kind === '3d' ? 0 : 1);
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
});
