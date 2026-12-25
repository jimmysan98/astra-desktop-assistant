import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { openEdge, edge, until } from './dashboard_edge.mjs';

function installAvatar() {
  window.log = [];
  window.state = { mic: false, active: false };
  window.pywebview = { api: {
    get_avatar: async () => ({kind:'2.5d',model:'kujira'}),
    get_overlay_state: async () => ({visible:true, anchor:'free', pose:'standing',viewport:[0,56/656,1,600/656]}),
    get_avatar_pc_state: async () => ({...state}),
    open_avatar_pc: async () => { log.push('composer'); return true; },
    toggle_offline_stt: async enabled => { log.push('mic:' + enabled); state.mic = enabled; return true; },
    stop_pc_control: async () => { log.push('stop'); state.active = false; return true; },
    on_avatar_click: async () => { log.push('chat'); },
  } };
}

test('Avatar PC bar · target, level, one-click stop, collapse and visibility', { skip: !existsSync(edge), timeout: 70000 }, async t => {
  const {command, navigate, evaluate, shot, setViewport, click} = await openEdge(t, installAvatar, process.env.ASTRA_TEST_SHOTS_DIR);
  await setViewport(420,656);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.querySelector("#avatar-pc").hidden'), 'avatar and controls');
  await evaluate("document.body.style.setProperty('background','#181c24','important')");
  async function press(sel) {
    const xy = await evaluate(`(() => {
      const el = document.querySelector('${sel}'), r = el.getBoundingClientRect();
      return {x: r.left+r.width/2, y: r.top+r.height/2};
    })()`);
    for (const type of ['mouseMoved','mousePressed','mouseReleased']) {
      await command('Input.dispatchMouseEvent', {type, ...xy, button:type === 'mouseMoved' ? 'none' : 'left',clickCount:1});
    }
  }
  assert.ok(await evaluate('document.querySelector("#avatar-pc-open img").naturalWidth > 0'));
  await shot('astra-pc-idle');
  await press('#avatar-pc-open');
  await click('#avatar-pc-mic');
  assert.deepEqual(await evaluate('log'), ['composer']);
  await press('#avatar-pc-mic');
  await until(() => evaluate('document.querySelector("#avatar-pc").dataset.mode === "listening"'), 'mic');
  await evaluate("avatarController.receive({type:'avatar.overlay',controls:{level:1}})");
  assert.ok(await evaluate('document.querySelector("#avatar-pc-wave path").getBBox().height > 18'));
  await evaluate(`for (let i=0; i<41; i++) avatarController.receive({
    type:'avatar.overlay', controls:{level: (.18+.8*Math.sin(i*.25)**2)*Math.abs(Math.sin(i*3.8))}
  }); true`);
  assert.ok(await evaluate('document.querySelector("#avatar-pc-wave path").getBBox().height > 8'));
  await command('Input.dispatchMouseEvent',{type:'mouseMoved',x:5,y:2});
  await shot('astra-pc-voice');
  await evaluate("state.active = true; avatarController.receive({type:'avatar.overlay',controls:{active:true}})");
  await shot('astra-pc-working');
  await evaluate("avatarController.receive({type:'avatar.overlay',controls:{active:true,completed:12}})");
  assert.match(await evaluate('document.querySelector("#avatar-pc-open span").textContent'), /12 · Esc/);
  await shot('astra-pc-auto');
  await press('#avatar-pc-mic');
  await until(() => evaluate('document.querySelector("#avatar-pc").dataset.mode === "idle"'), 'stopped');
  assert.doesNotMatch(await evaluate('document.querySelector("#avatar-pc-open span").textContent'), /Esc/);
  assert.deepEqual(await evaluate('log'), ['composer','mic:true','stop','mic:false']);
  await press('#avatar-pc-hide');
  assert.ok(await evaluate('document.querySelector("#avatar-pc").classList.contains("compact")'));
  await press('#avatar-pc-open');
  assert.ok(await evaluate('!document.querySelector("#avatar-pc").classList.contains("compact")'));
  // Moving towards Stop can cancel a chat task before the click reaches the
  // button. It has already changed back to a microphone by pointerdown.
  await evaluate(`for (const active of [true, false]) {
    state.active = active;
    avatarController.receive({type:'avatar.overlay',controls:{active}});
  }`);
  await press('#avatar-pc-mic');
  assert.deepEqual(await evaluate('log'), ['composer','mic:true','stop','mic:false'],
                   'A click meant for Stop must not start a new recording');
  await press('#avatar-pc-mic');
  await until(() => evaluate('state.mic'), 'deliberate microphone click following takeover');
  await press('#avatar-pc-mic');
  await until(() => evaluate('!state.mic'), 'microphone stopped');
  await evaluate("avatarController.applyOverlayState({fullscreen:true})");
  assert.equal(await evaluate('document.querySelector("#avatar-pc").hidden'),true);
  await evaluate("avatarController.applyOverlayState({fullscreen:false})");
  for (const [kind, model, pose, viewport, lift] of [
    ['2.5d','kujira','walking',[0,56/656,1,600/656],0],
    ['2d','kujira','sitting',[.2,.48,.55,.52],.21],
    ['2.5d','kujira','lying',[.1,.52,.85,.33],0],
    ...(existsSync('ui/avatar/assets/models/White_Haired_Girl.vrm') ?
      [['3d','white-haired-girl','standing',[0,56/656,1,600/656],0],
       ['3d','white-haired-girl','sitting',[.15,.4,.65,.6],.12]] : [])
  ]) {
    await evaluate('avatarController.loadModel('+JSON.stringify({kind,model,pose})+')');
    await evaluate('avatarController.applyOverlayState('+JSON.stringify({pose,viewport,seat_lift:lift})+')');
    await until(() => evaluate('window.avatar?.isReady() && !document.querySelector("#avatar-pc").hidden'), pose);
    await shot('astra-pc-' + model + '-' + pose);
    await until(() => evaluate(`(() => {
      const p=document.querySelector('#avatar-pc').getBoundingClientRect();
      const r=document.querySelector('#canvas-container').getBoundingClientRect();
      const h=avatar.getViewer().headBounds;
      return p.left>=0 && p.right<=innerWidth && p.top>=0 && p.bottom<innerHeight &&
        (!h || p.bottom < r.top + h.y*r.height);
    })()`), pose+' position');
  }
});

test('The Stop button remains usable by keyboard and pointer after a DPI change',
  { skip: !existsSync(edge), timeout: 45000 }, async t => {
    const { command, navigate, evaluate, setViewport } = await openEdge(t, installAvatar);
    await setViewport(420, 656);
    await navigate('avatar/avatar.html');
    await until(() => evaluate('window.avatar?.isReady() && !document.querySelector("#avatar-pc").hidden'), 'avatar ready');
    const key = async (key, code, windowsVirtualKeyCode) => {
      for (const type of ['keyDown', 'keyUp']) {
        await command('Input.dispatchKeyEvent', { type, key, code, windowsVirtualKeyCode,
          ...(type === 'keyDown' && key !== 'Tab' ? { text: key === 'Enter' ? '\r' : ' ' } : {}) });
      }
    };
    for (const scale of [1, 1.25, 1.5]) {
      for (const narrow of [true, false]) {
        const w = narrow ? 257 : 504, h = narrow ? 266 : 776;
        const vw = narrow ? 147 / w : 1;
        await setViewport(w, h, scale);
        await evaluate(`avatarController.applyOverlayState({
          pose:'standing', viewport:[${(1-vw)/2}, ${56/h}, ${vw}, ${1-56/h}]
        });
        log.length = 0;
        state.active = true;
        avatarController.receive({type:'avatar.overlay', controls:state});
        document.querySelector('#avatar-pc-open').focus()`);
        await until(() => evaluate(`(() => {
          const button = document.querySelector('#avatar-pc-mic');
          const r = button.getBoundingClientRect();
          return devicePixelRatio === ${scale} && r.left >= 0 && r.right <= innerWidth &&
            r.top >= 0 && r.bottom <= innerHeight && r.width >= 30 && r.height >= 30 &&
            document.elementFromPoint(r.left+r.width/2, r.top+r.height/2) === button;
        })()`), 'visible stop button at ' + scale);
        await key('Tab', 'Tab', 9);
        assert.equal(await evaluate('document.activeElement.id'), 'avatar-pc-mic');
        if (narrow) await key(' ', 'Space', 32);
        else await key('Enter', 'Enter', 13);
        await until(() => evaluate('document.querySelector("#avatar-pc").dataset.mode === "idle"'),
          'stopped by ' + (narrow ? 'Space' : 'Enter') + ' at DPR ' + scale);
        assert.deepEqual(await evaluate('log'), ['stop']);
      }
    }
  });
