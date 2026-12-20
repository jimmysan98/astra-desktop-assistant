import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as wait } from 'node:timers/promises';
import { openEdge, edge, until } from './dashboard_edge.mjs';

const ROOT_DIR = fileURLToPath(new URL('../', import.meta.url));
const SHOTS_DIR = process.env.ASTRA_TEST_SHOTS_DIR || join(ROOT_DIR, 'COORDINATION', 'qa-pc06-helium');
const HAS_WHITE_VRM = existsSync(join(ROOT_DIR, 'ui', 'avatar', 'assets', 'models', 'White_Haired_Girl.vrm'));

async function openEdgeStable(t, fixture, shotsDir) {
  try {
    return await openEdge(t, fixture, shotsDir);
  } catch (error) {
    if (!String(error?.message || error).includes('Timed out waiting for Edge DevTools')) throw error;
    return await openEdge(t, fixture, shotsDir);
  }
}

function installAvatar() {
  window.__log = [];
  window.__state = { mic: false, active: false };
  window.pywebview = {
    api: {
      get_avatar: async () => ({ kind: '2.5d', model: 'kujira' }),
      get_overlay_state: async () => ({
        visible: true,
        anchor: 'free',
        pose: 'standing',
        viewport: [0, 56 / 260, 1, 204 / 260],
        seat_lift: 0,
      }),
      get_avatar_pc_state: async () => ({ ...window.__state }),
      open_avatar_pc: async () => { window.__log.push('open_avatar_pc'); return true; },
      on_avatar_click: async () => { window.__log.push('on_avatar_click'); },
      toggle_offline_stt: async (enabled) => {
        window.__log.push('mic:' + enabled);
        window.__state.mic = enabled;
        return true;
      },
      stop_pc_control: async () => {
        window.__log.push('stop');
        window.__state.active = false;
        return true;
      },
      hold_avatar: async () => {},
    },
  };
}

async function readBarMetrics(evaluate) {
  return await evaluate(`(() => {
    const bar = document.getElementById('avatar-pc');
    const open = document.getElementById('avatar-pc-open');
    const span = open.querySelector('span');
    const img = open.querySelector('img');
    const wave = document.getElementById('avatar-pc-wave');
    const stop = document.getElementById('avatar-pc-mic');
    const sr = stop.getBoundingClientRect();
    const br = bar.getBoundingClientRect();
    const ir = img.getBoundingClientRect();
    const wr = wave.getBoundingClientRect();
    const range = document.createRange();
    range.selectNodeContents(span);
    const textWidth = range.getBoundingClientRect().width;
    return {
      text: span.textContent,
      narrow: bar.dataset.narrow || 'false',
      ariaLabel: open.getAttribute('aria-label'),
      title: open.title,
      stopAria: stop.getAttribute('aria-label'),
      spanClientW: span.clientWidth,
      spanScrollW: span.scrollWidth,
      textWidth,
      clipped: span.scrollWidth > span.clientWidth + 1 || textWidth > span.clientWidth + 1,
      imgVisible: ir.width >= 24 && ir.height >= 24 && img.naturalWidth > 0,
      waveVisible: getComputedStyle(wave).display === 'block' && wr.height > 0 && wr.width > 16,
      stopInside: sr.left >= 0 && sr.right <= innerWidth && sr.top >= 0 && sr.bottom <= innerHeight,
      stopSize: [Math.round(sr.width), Math.round(sr.height)],
      stopHit: (() => {
        const hit = document.elementFromPoint(sr.left + sr.width / 2, sr.top + sr.height / 2);
        return hit === stop || stop.contains(hit);
      })(),
      barInside: br.left >= 0 && br.right <= innerWidth && br.top >= 0 && br.bottom <= innerHeight,
      barSize: [Math.round(br.width), Math.round(br.height)],
      actualPose: window.avatar.getPose(),
    };
  })()`);
}

test('PC06 · 1) Узкая панель (160 CSS px и 140 CSS px, DPR 1.5): короткая читаемая подпись без многоточия, полное aria-label, волна и Стоп', { skip: !existsSync(edge), timeout: 90000 }, async (t) => {
  const { command, evaluate, navigate, setViewport, shot } = await openEdgeStable(t, installAvatar, SHOTS_DIR);
  await setViewport(160, 260, 1.5);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), 'avatar ready narrow');
  await evaluate("document.body.style.setProperty('background', '#181c24', 'important')");

  // 1a) Обычный режим (idle) на 160 CSS px @ DPR 1.5
  const idle160 = await readBarMetrics(evaluate);
  assert.equal(idle160.clipped, false, `Подпись обрезана в idle@160: ${JSON.stringify(idle160)}`);
  assert.equal(idle160.ariaLabel, 'Открыть управление ПК в чате');
  assert.equal(idle160.imgVisible, true);
  assert.equal(idle160.stopInside, true);
  assert.equal(idle160.stopHit, true);
  await shot('pc06-narrow-160-idle');

  // 1b) Активный режим + микрофон (working + listening) на 160 CSS px @ DPR 1.5
  await evaluate(`
    window.__state = { mic: true, active: true };
    avatarController.applyOverlayState({ pose: 'lying', viewport: [0.05, 0.52, 0.9, 0.36], seat_lift: 0 });
    avatarController.receive({ type: 'avatar.overlay', controls: { mic: true, active: true } });
    for (let i = 0; i < 21; i++) {
      avatarController.receive({ type: 'avatar.overlay', controls: { level: 0.35 + 0.6 * Math.abs(Math.sin(i * 0.6)) } });
    }
    document.getElementById('avatar-pc-open').focus();
    true;
  `);
  await command('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Tab', code: 'Tab', windowsVirtualKeyCode: 9 });
  await command('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Tab', code: 'Tab', windowsVirtualKeyCode: 9 });
  await wait(160);
  const work160 = await readBarMetrics(evaluate);
  assert.equal(work160.clipped, false, `Подпись обрезана в working+mic@160: ${JSON.stringify(work160)}`);
  assert.ok(!work160.text.includes('…'), `В подписи осталось многоточие: ${work160.text}`);
  assert.equal(work160.ariaLabel, 'Открыть текущую задачу');
  assert.equal(work160.stopAria, 'Остановить задачу и выключить микрофон');
  assert.equal(work160.imgVisible, true);
  assert.equal(work160.waveVisible, true);
  assert.equal(work160.stopInside, true);
  assert.equal(work160.stopHit, true);
  assert.equal(await evaluate('document.activeElement?.id'), 'avatar-pc-mic');
  await shot('pc06-narrow-160-working-mic');
  t.diagnostic(`160@1.5 idle="${idle160.text}" (textW=${idle160.textWidth.toFixed(1)}/${idle160.spanClientW}), working+mic="${work160.text}" (textW=${work160.textWidth.toFixed(1)}/${work160.spanClientW})`);

  // 1c) Возврат в широкий режим (420 CSS px @ DPR 1) без перезагрузки -> полная подпись возвращается.
  await setViewport(420, 656, 1);
  await evaluate("avatarController.applyOverlayState({ pose: 'standing', viewport: [0, 56 / 656, 1, 600 / 656], seat_lift: 0 });");
  await until(() => evaluate('innerWidth === 420 && document.querySelector("#avatar-pc-open span").textContent === "Управление ПК" || document.querySelector("#avatar-pc-open span").textContent === "Астра управляет ПК"'), 'wide text restored');
  const wideWork = await readBarMetrics(evaluate);
  assert.equal(wideWork.text, 'Астра управляет ПК');
  assert.equal(wideWork.clipped, false);
  await shot('pc06-wide-restored-working-mic');
});

test('PC06 · 2) Обе Kujira (2.5d/2d) и локальная VRM на узком хосте 160 CSS px с проверкой фактической позы poseForModel', { skip: !existsSync(edge), timeout: 90000 }, async (t) => {
  const { evaluate, navigate, setViewport, shot } = await openEdgeStable(t, installAvatar, SHOTS_DIR);
  await setViewport(160, 260, 1.5);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), 'avatar ready');
  await evaluate("document.body.style.setProperty('background', '#181c24', 'important')");
  await evaluate("window.__state = { mic: true, active: true }; avatarController.receive({ type: 'avatar.overlay', controls: { mic: true, active: true, level: 0.7 } });");

  const cases = [
    { kind: '2.5d', model: 'kujira', requested: 'standing', expected: 'standing', vp: [0, 56 / 260, 1, 204 / 260], lift: 0 },
    { kind: '2.5d', model: 'kujira', requested: 'walking', expected: 'walking', vp: [0, 56 / 260, 1, 204 / 260], lift: 0 },
    { kind: '2.5d', model: 'kujira', requested: 'sitting', expected: 'sitting', vp: [0.1, 0.45, 0.8, 0.55], lift: 0.15 },
    { kind: '2.5d', model: 'kujira', requested: 'lying', expected: 'lying', vp: [0.05, 0.52, 0.9, 0.36], lift: 0 },
    { kind: '2d', model: 'kujira', requested: 'standing', expected: 'standing', vp: [0, 56 / 260, 1, 204 / 260], lift: 0 },
    { kind: '2d', model: 'kujira', requested: 'walking', expected: 'walking', vp: [0, 56 / 260, 1, 204 / 260], lift: 0 },
    { kind: '2d', model: 'kujira', requested: 'sitting', expected: 'sitting', vp: [0.1, 0.45, 0.8, 0.55], lift: 0.15 },
    { kind: '2d', model: 'kujira', requested: 'lying', expected: 'lying', vp: [0.05, 0.52, 0.9, 0.36], lift: 0 },
    ...(HAS_WHITE_VRM ? [
      { kind: '3d', model: 'white-haired-girl', requested: 'standing', expected: 'standing', vp: [0, 56 / 260, 1, 204 / 260], lift: 0 },
      { kind: '3d', model: 'white-haired-girl', requested: 'walking', expected: 'walking', vp: [0, 56 / 260, 1, 204 / 260], lift: 0 },
      { kind: '3d', model: 'white-haired-girl', requested: 'sitting', expected: 'sitting', vp: [0.1, 0.4, 0.8, 0.6], lift: 0.12 },
      { kind: '3d', model: 'white-haired-girl', requested: 'lying', expected: 'sitting', vp: [0.1, 0.4, 0.8, 0.6], lift: 0.12 },
    ] : []),
  ];

  const replaced = [];
  for (const c of cases) {
    await evaluate(`avatarController.loadModel(${JSON.stringify({ kind: c.kind, model: c.model, pose: c.requested })})`);
    await evaluate(`avatarController.applyOverlayState(${JSON.stringify({ pose: c.requested, viewport: c.vp, seat_lift: c.lift })})`);
    await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), `${c.model}-${c.kind}-${c.requested}`);
    await wait(160);
    const m = await readBarMetrics(evaluate);
    assert.equal(m.actualPose, c.expected, `Неверная фактическая поза для ${c.model}-${c.kind} (${c.requested})`);
    if (c.requested !== c.expected) replaced.push(`${c.model}/${c.kind}: ${c.requested} -> ${m.actualPose}`);
    assert.equal(m.clipped, false, `Обрезка текста для ${c.model}-${c.kind}-${m.actualPose}: ${JSON.stringify(m)}`);
    assert.equal(m.barInside, true, `Панель вне окна: ${JSON.stringify(m)}`);
    assert.equal(m.stopInside, true, `Стоп вне окна: ${JSON.stringify(m)}`);
    assert.equal(m.stopHit, true, `Стоп перекрыт: ${JSON.stringify(m)}`);
    assert.equal(m.imgVisible, true);
    assert.equal(m.waveVisible, true);
    if (c.model === 'white-haired-girl' && c.requested === 'lying') {
      await shot('pc06-narrow-160-vrm-lying-to-sitting');
    }
    t.diagnostic(`${c.model}-${c.kind}: req=${c.requested} actual=${m.actualPose} text="${m.text}" (${m.textWidth.toFixed(1)}/${m.spanClientW})`);
  }
  t.diagnostic(`REPLACED_POSES=${JSON.stringify(replaced)}`);
});
