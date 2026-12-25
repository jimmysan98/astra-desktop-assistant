import assert from 'node:assert/strict';
import test from 'node:test';
import { existsSync } from 'node:fs';
import { edge, openEdge, until } from './dashboard_edge.mjs';
import { isPCRequest } from '../ui/dashboard/pc_control.mjs';

test('Index typed computer commands privately before the first archive write', () => {
  for (const text of ['нажми Enter', 'Астра, нажми контрол эф', 'в окне Блокнот напечатай Ёж!',
    'Астра, в окне Блокнот: набери Ёж!', 'ПК, выдели всё', 'введи текст Мой текст',
    'пожалуйста, кликни 80 65', 'перетащи 10 20 в 180 90', 'нажми кнопку Печать']) {
    assert.equal(isPCRequest(text), true, text);
  }
  for (const text of ['не нажимай Enter', 'напиши рассказ', 'кликер', 'что значит нажми Enter?']) {
    assert.equal(isPCRequest(text), false, text);
  }
});

function fixture() {
  window.pywebview = { api: {
    get_avatar: async () => ({ kind: '2.5d', model: 'kujira' }),
    get_overlay_state: async () => ({ visible: true, anchor: 'free', pose: 'standing',
      viewport: [0, 152 / 752, 1, 600 / 752] }),
    get_avatar_pc_state: async () => ({ mic: true, active: false }),
    hold_avatar: async () => {},
  } };
}

test('Native caption dispatch, clipped monitor, stale speech and immediate interruption',
  { skip: !existsSync(edge), timeout: 60000 }, async t => {
    const { setViewport, navigate, evaluate, shot } = await openEdge(t, fixture, process.env.ASTRA_TEST_SHOTS_DIR);
    await setViewport(420, 752);
    await navigate('avatar/avatar.html');
    await until(() => evaluate('window.avatar?.isReady() && !document.querySelector("#avatar-pc").hidden'), 'avatar');
    await evaluate(`document.body.style.setProperty('background','#171b23','important');
      for (let i = 0; i < 30; i++) avatarController.receive({ type:'avatar.overlay',
        controls:{ level:Math.abs(Math.sin(i * 2.2)) ** 2 * .65 } }); true`);
    const send = (epoch, text, interrupted = false) => evaluate(
      'window.avatarController?.receive(' + JSON.stringify({
        type: 'avatar.overlay', caption: { epoch, text, interrupted },
      }) + ')');
    const measure = () => evaluate(`(() => {
      const c = document.getElementById('avatar-caption');
      const b = document.getElementById('avatar-pc').getBoundingClientRect();
      const r = c.getBoundingClientRect();
      const stage = document.getElementById('app-container').getBoundingClientRect();
      // The transparent margin inside the canvas is usable. Compare against
      // the model's head, including the actual seat and scale transforms.
      const canvas = avatarController.canvas.parentElement.getBoundingClientRect();
      const head = avatar.getViewer().headBounds;
      const headTop = head ? canvas.top + (head.y - head.ry) * canvas.height : canvas.top;
      const mic = document.getElementById('avatar-pc-mic').getBoundingClientRect();
      return { shown: !c.hidden, text: c.textContent.trim(), fits: r.top >= b.bottom && r.left >= 0 &&
        r.right <= innerWidth && r.bottom < headTop, click: document.elementFromPoint(mic.left + 14, mic.top + 14)
          .closest('button')?.id, feet: Math.round(stage.bottom) };
    })()`);
    await send('11', 'Сейчас открою браузер.');
    await shot('astra-speaking');
    assert.deepEqual(await measure(), { shown: true, text: 'Сейчас открою браузер.', fits: true,
      click: 'avatar-pc-mic', feet: 752 });
    await send('11', 'Могу нажать Enter или найти кнопку на экране.');
    assert.ok((await measure()).text.includes('Enter'));
    await send('12', 'Управление у вас.');
    await send('11', 'Это устаревшая фраза.');
    await send('11', '', true);
    assert.equal((await measure()).text, 'Управление у вас.');
    await send('12', '', true);
    await send('12', 'Не возвращать после остановки.');
    assert.equal((await measure()).shown, false);

    await setViewport(160, 266);
    await evaluate('avatarController.applyOverlayState({viewport:[0,56/266,1,210/266]})');
    await send('13', 'Проверяю окно и жду подтверждения.');
    const small = await measure();
    assert.equal(small.fits, true);
    assert.equal(small.feet, 266);
    await shot('astra-small-caption');
    await send('13', '');
    await until(async () => !(await measure()).shown, 'caption cleared');
    assert.equal(await evaluate('document.getElementById("app-container").style.getPropertyValue("--speech-fit")'), '');
  });
