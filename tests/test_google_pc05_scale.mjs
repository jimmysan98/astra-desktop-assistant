import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { existsSync } from 'node:fs';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as wait } from 'node:timers/promises';
import { openEdge, edge, until } from './dashboard_edge.mjs';

const ROOT_DIR = fileURLToPath(new URL('../', import.meta.url));
const SHOTS_DIR = process.env.ASTRA_TEST_SHOTS_DIR || join(ROOT_DIR, 'COORDINATION', 'qa-pc05-helium');
const HAS_WHITE_VRM = existsSync(join(ROOT_DIR, 'ui', 'avatar', 'assets', 'models', 'White_Haired_Girl.vrm'));

async function openEdgeStable(t, fixture, shotsDir) {
  try {
    return await openEdge(t, fixture, shotsDir);
  } catch (error) {
    if (!String(error?.message || error).includes('Timed out waiting for Edge DevTools')) throw error;
    return await openEdge(t, fixture, shotsDir);
  }
}

async function createMockWs(t) {
  const received = [];
  const sockets = new Set();
  const server = createServer();
  server.on('upgrade', (req, socket) => {
    const key = req.headers['sec-websocket-key'];
    const accept = createHash('sha1').update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest('base64');
    socket.write(
      'HTTP/1.1 101 Switching Protocols\r\n'
      + 'Upgrade: websocket\r\n'
      + 'Connection: Upgrade\r\n'
      + `Sec-WebSocket-Accept: ${accept}\r\n\r\n`,
    );
    sockets.add(socket);
    socket.on('close', () => sockets.delete(socket));
    socket.on('error', () => sockets.delete(socket));
    socket.on('data', (chunk) => {
      if ((chunk[0] & 0x0f) !== 1) return;
      let len = chunk[1] & 0x7f;
      let offset = 2;
      if (len === 126) { len = chunk.readUInt16BE(2); offset = 4; }
      else if (len === 127) { len = Number(chunk.readBigUInt64BE(2)); offset = 10; }
      const mask = chunk.subarray(offset, offset + 4);
      const payload = Buffer.from(chunk.subarray(offset + 4, offset + 4 + len));
      for (let i = 0; i < payload.length; i++) payload[i] ^= mask[i & 3];
      try {
        const msg = JSON.parse(payload.toString('utf8'));
        received.push(msg);
        if (msg.type === 'auth') send({ v: 1, type: 'ready' });
      } catch { /* ignore non-JSON */ }
    });
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const send = (obj) => {
    const body = Buffer.from(JSON.stringify(obj), 'utf8');
    const hdr = body.length < 126
      ? Buffer.from([0x81, body.length])
      : Buffer.from([0x81, 126, (body.length >> 8) & 0xff, body.length & 0xff]);
    const frame = Buffer.concat([hdr, body]);
    for (const s of sockets) if (!s.destroyed) s.write(frame);
  };
  const dropAll = () => {
    for (const s of sockets) s.destroy();
    sockets.clear();
  };
  t.after(() => {
    dropAll();
    server.closeAllConnections?.();
    server.close();
  });
  return {
    url: `ws://127.0.0.1:${server.address().port}/v1`,
    received,
    send,
    dropAll,
    clientCount: () => sockets.size,
  };
}

function makeAvatarFixture(wsUrl = null) {
  return `(() => {
    window.__log = [];
    window.__syncCalls = 0;
    window.__state = { mic: false, active: false };
    window.__wsUrl = ${JSON.stringify(wsUrl)};
    const api = {
      get_avatar: async () => ({ kind: '2.5d', model: 'kujira' }),
      get_overlay_state: async () => ({
        visible: true,
        anchor: 'free',
        pose: 'standing',
        viewport: [0, 56 / 656, 1, 600 / 656],
        seat_lift: 0,
      }),
      get_avatar_pc_state: async () => {
        window.__syncCalls += 1;
        return { ...window.__state };
      },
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
    };
    if (window.__wsUrl) {
      api.get_ws_config = async () => ({ url: window.__wsUrl, token: 'pc05-test-token' });
    }
    window.pywebview = { api };
  })()`;
}

function makeDashboardFixture(wsUrl) {
  return `(() => {
    window.pywebview = {
      api: {
        get_ws_config: async () => ({ url: ${JSON.stringify(wsUrl)}, token: 'pc05-dash-token' }),
        get_voice_access: async () => ({}),
        get_profile: async () => ({
          name: 'Тест', provider: 'deepseek', model: 'deepseek-flash',
          memory: false, web: false, wake_name: 'Астра', wake_only: false, offline: true,
        }),
        get_avatar: async () => ({ kind: '2.5d', model: 'kujira', label: 'Kujira', custom: false }),
        get_avatar_library: async () => [],
        get_overlay_state: async () => ({ visible: true, anchor: 'free', pose: 'standing' }),
        get_commands: async () => [],
        list_voices: async () => [],
        get_stt_state: async () => ({ running: false }),
        new_conversation: async () => ({ id: 'thread-pc05-1' }),
        prepare_chat_file: async (name) => ({ token: 'c'.repeat(32), name, size: 10, kind: 'text', excerpt: 'mock' }),
        remove_chat_file: async () => true,
        resolve_pc_review: async () => true,
        pc_preview: async () => null,
        stop_pc_control: async () => true,
      },
    };
  })()`;
}

async function dispatchKey(command, key, code, vk, { repeat = false, type = null } = {}) {
  const sendOne = async (t) => {
    await command('Input.dispatchKeyEvent', {
      type: t,
      key,
      code,
      windowsVirtualKeyCode: vk,
      autoRepeat: repeat,
      ...(t === 'keyDown' && key !== 'Tab' && !repeat ? { text: key === 'Enter' ? '\r' : ' ' } : {}),
    });
  };
  if (type) await sendOne(type);
  else {
    await sendOne('keyDown');
    await sendOne('keyUp');
  }
}

async function trustedMouse(command, type, x, y, button = 'none', clickCount = 1) {
  await command('Input.dispatchMouseEvent', { type, x, y, button, clickCount });
}

test('PC05 · 1) Переподключение WS /v1: восстановление голосовой волны и состояния кнопки без самовключения микрофона', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const ws = await createMockWs(t);
  const { evaluate, navigate, setViewport, shot } = await openEdgeStable(t, makeAvatarFixture(ws.url), SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden && avatarController.stream.state === "ready"'), 'avatar WS ready');
  await evaluate("document.body.style.setProperty('background', '#181c24', 'important')");

  // Включаем working + listening через поток и рисуем ненулевую волну.
  await evaluate("window.__state = { mic: true, active: true };");
  ws.send({ v: 1, type: 'avatar.overlay', controls: { mic: true, active: true } });
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working" && document.getElementById("avatar-pc").dataset.mic === "true"'), 'working+mic active');
  for (let i = 0; i < 21; i++) {
    ws.send({ v: 1, type: 'avatar.overlay', controls: { level: 0.35 + 0.6 * Math.abs(Math.sin(i * 0.7)) } });
  }
  await until(() => evaluate('document.querySelector("#avatar-pc-wave path").getBBox().height > 6'), 'wave visible before disconnect');
  const heightBefore = await evaluate('document.querySelector("#avatar-pc-wave path").getBBox().height');
  const syncsBefore = await evaluate('window.__syncCalls');

  // Разрываем реальный loopback WS /v1, дожидаемся reconnecting и последующего автопереподключения.
  ws.dropAll();
  await until(() => evaluate('avatarController.stream.state === "reconnecting"'), 'stream reconnecting');
  await until(() => evaluate(`avatarController.stream.state === "ready" && window.__syncCalls > ${syncsBefore}`), 'stream reconnected and synced');
  await wait(120);

  // Волна и состояние кнопки «Стоп» должны восстановиться без повторного включения микрофона.
  const afterReconnect = await evaluate(`(() => {
    const bar = document.getElementById('avatar-pc');
    const wave = document.getElementById('avatar-pc-wave');
    const mic = document.getElementById('avatar-pc-mic');
    return {
      mode: bar.dataset.mode,
      micAttr: bar.dataset.mic,
      waveDisplay: getComputedStyle(wave).display,
      waveHeight: wave.querySelector('path').getBBox().height,
      micTitle: mic.title,
      log: [...window.__log],
    };
  })()`);
  assert.equal(afterReconnect.mode, 'working');
  assert.equal(afterReconnect.micAttr, 'true');
  assert.equal(afterReconnect.waveDisplay, 'block');
  assert.ok(afterReconnect.waveHeight >= 6, `Волна не сохранилась после переподключения: before=${heightBefore}, after=${afterReconnect.waveHeight}`);
  assert.equal(afterReconnect.micTitle, 'Остановить задачу и выключить микрофон');
  assert.deepEqual(afterReconnect.log, [], 'Переподключение не должно вызывать toggle_offline_stt');

  // Подаём свежий уровень после переподключения -> волна продолжает обновляться.
  ws.send({ v: 1, type: 'avatar.overlay', controls: { level: 0.95 } });
  await wait(80);
  await shot('pc05-reconnect-wave-restored');

  // Сценарий 2: во время обрыва сервер выключил микрофон и завершил задачу -> UI обязан вернуться в idle.
  const syncs2 = await evaluate('window.__syncCalls');
  await evaluate('window.__state = { mic: false, active: false };');
  ws.dropAll();
  await until(() => evaluate('avatarController.stream.state === "reconnecting"'), 'second disconnect');
  await until(() => evaluate(`avatarController.stream.state === "ready" && window.__syncCalls > ${syncs2}`), 'second reconnect');
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "idle" && document.getElementById("avatar-pc").dataset.mic === "false"'), 'reset to idle after server stop');
  assert.deepEqual(await evaluate('window.__log'), []);
  t.diagnostic(`INFO waveBefore=${heightBefore.toFixed(1)} waveAfter=${afterReconnect.waveHeight.toFixed(1)}`);
});

test('PC05 · 2) Открытый чат и astra-open-pc: сохранение незаконченного черновика без автоотправки', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const ws = await createMockWs(t);
  const { evaluate, navigate, setViewport, shot } = await openEdgeStable(t, makeDashboardFixture(ws.url), SHOTS_DIR);
  await setViewport(1024, 640, 1);
  await navigate('dashboard/dashboard.html');
  await until(() => evaluate('document.querySelector("#agent-status")?.dataset.state === "ready"'), 'dashboard ready');

  // 1) Незаконченный черновик в уже открытом однострочном поле чата (<input type="text">) -> текст сохраняется целиком.
  const draft = 'незаконченный черновик: проверь кнопку Сохранить в окне';
  await evaluate(`(() => {
    const input = document.getElementById('chat-input-text');
    input.value = ${JSON.stringify(draft)};
    input.focus();
    input.setSelectionRange(10, 10);
    window.dispatchEvent(new Event('astra-open-pc'));
    return true;
  })()`);
  await wait(120);
  const r1 = await evaluate(`({
    val: document.getElementById('chat-input-text').value,
    focus: document.activeElement?.id,
    hintVisible: !document.getElementById('pc-hint').hidden,
  })`);
  assert.ok(r1.val.includes(draft), `Черновик повреждён: ${JSON.stringify(r1)}`);
  assert.equal(r1.val, 'ПК, ' + draft);
  assert.equal(r1.focus, 'chat-input-text');
  assert.equal(r1.hintVisible, true);
  await shot('pc05-draft-preserved-after-open-pc');

  // 2) Повторный вызов astra-open-pc не дублирует префикс и сохраняет черновик.
  await evaluate("window.dispatchEvent(new Event('astra-open-pc'));");
  assert.equal(await evaluate('document.getElementById("chat-input-text").value'), 'ПК, ' + draft);

  // 3) Черновик с ведущими пробелами и префиксом 'ПК, ' не получает второй префикс.
  await evaluate("document.getElementById('chat-input-text').value = '   ПК, черновик с пробелами'; window.dispatchEvent(new Event('astra-open-pc'));");
  assert.equal(await evaluate('document.getElementById("chat-input-text").value'), '   ПК, черновик с пробелами');

  // 4) Во время активной задачи ПК (pc.active === true) черновик вообще не изменяется.
  ws.send({ v: 1, type: 'chat.user', id: 'pc05active', text: 'ПК, найди Печать', local_preview: true });
  await wait(60);
  ws.send({
    v: 1,
    type: 'pc.review',
    id: 'pc05active',
    token: 'd'.repeat(32),
    windows: ['chrome.exe — Окно'],
    preview: false,
    cloud: 'Сервис DeepSeek (deepseek-flash) получит запрос.',
    description: 'найди Печать',
  });
  await until(() => evaluate('document.getElementById("pc-review").open'), 'pc-review open');
  await evaluate("document.getElementById('chat-input-text').value = 'новый черновик'; window.dispatchEvent(new Event('astra-open-pc'));");
  assert.equal(await evaluate('document.getElementById("chat-input-text").value'), 'новый черновик');
  assert.equal(ws.received.filter((m) => m.type === 'chat.send').length, 0);
});

test('PC05 · 3) Эмуляция DPR 1 / 1.25 / 1.5, крайние ширины хоста, смена поз без перезагрузки, Tab и однократный Enter/Space', { skip: !existsSync(edge), timeout: 90000 }, async (t) => {
  const { command, evaluate, navigate, setViewport, shot } = await openEdgeStable(t, makeAvatarFixture(null), SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), 'avatar ready');
  await evaluate("document.body.style.setProperty('background', '#181c24', 'important')");

  // Эмуляция DPR 1 / 1.25 / 1.5 (НЕ реальное системное масштабирование Windows)
  // Крайние ширины хоста (140 и 640 px) + смена поз/модели без перезагрузки.
  const matrix = [
    { dpr: 1, w: 140, h: 240, pose: 'standing', vp: [0, 56 / 240, 1, 184 / 240], lift: 0, key: 'Enter', model: 'kujira', kind: '2.5d' },
    { dpr: 1.25, w: 640, h: 900, pose: 'sitting', vp: [0.2, 0.48, 0.55, 0.52], lift: 0.21, key: 'Space', model: 'kujira', kind: '2d', shotName: 'pc05-dpr125-max-width-sitting-mic' },
    { dpr: 1.5, w: 160, h: 260, pose: 'lying', vp: [0.05, 0.52, 0.9, 0.36], lift: 0, key: 'Enter', model: 'kujira', kind: '2.5d', shotName: 'pc05-dpr15-min-width-working-mic' },
    { dpr: 1.25, w: 180, h: 280, pose: 'walking', vp: [0, 56 / 280, 1, 224 / 280], lift: 0, key: 'Space', model: 'kujira', kind: '2.5d' },
    ...(HAS_WHITE_VRM ? [
      { dpr: 1.5, w: 640, h: 900, pose: 'sitting', vp: [0.15, 0.4, 0.65, 0.6], lift: 0.12, key: 'Enter', model: 'white-haired-girl', kind: '3d' },
    ] : []),
  ];

  for (const c of matrix) {
    await setViewport(c.w, c.h, c.dpr);
    await evaluate(`avatarController.loadModel(${JSON.stringify({ kind: c.kind, model: c.model, pose: c.pose })})`);
    await evaluate(`avatarController.applyOverlayState(${JSON.stringify({ pose: c.pose, viewport: c.vp, seat_lift: c.lift })})`);
    await until(() => evaluate(`window.avatar?.isReady() && devicePixelRatio === ${c.dpr} && innerWidth === ${c.w}`), `${c.w}x${c.h}@${c.dpr}`);
    await evaluate(`
      window.__log = [];
      window.__state = { mic: true, active: true };
      avatarController.receive({ type: 'avatar.overlay', controls: { mic: true, active: true, level: 0.85 } });
      for (let i = 0; i < 8; i++) avatarController.receive({ type: 'avatar.overlay', controls: { level: 0.4 + 0.5 * (i % 2) } });
      document.getElementById('avatar-pc-open').focus();
      true;
    `);
    await wait(120);
    const geom = await evaluate(`(() => {
      const bar = document.getElementById('avatar-pc');
      const stop = document.getElementById('avatar-pc-mic');
      const open = document.getElementById('avatar-pc-open');
      const wave = document.getElementById('avatar-pc-wave');
      const br = bar.getBoundingClientRect();
      const sr = stop.getBoundingClientRect();
      const cx = sr.left + sr.width / 2, cy = sr.top + sr.height / 2;
      return {
        bar: { l: br.left, t: br.top, r: br.right, b: br.bottom, w: br.width, h: br.height },
        stop: { l: sr.left, t: sr.top, r: sr.right, b: sr.bottom, w: sr.width, h: sr.height },
        openW: open.getBoundingClientRect().width,
        waveDisplay: getComputedStyle(wave).display,
        hitIsStop: document.elementFromPoint(cx, cy) === stop,
        viewport: [innerWidth, innerHeight],
        dpr: devicePixelRatio,
      };
    })()`);
    assert.equal(geom.waveDisplay, 'block', `Волна скрыта при ${c.w}×${c.h}@${c.dpr}: ${JSON.stringify(geom)}`);
    assert.ok(geom.stop.l >= 0 && geom.stop.r <= c.w && geom.stop.t >= 0 && geom.stop.b <= c.h, `Кнопка Стоп обрезана: ${JSON.stringify(geom)}`);
    assert.equal(geom.hitIsStop, true, `Кнопка Стоп перекрыта при ${c.w}×${c.h}@${c.dpr}: ${JSON.stringify(geom)}`);
    assert.ok(geom.stop.w >= 30 && geom.stop.h >= 30, `Область ввода Стоп слишком мала: ${JSON.stringify(geom)}`);
    if (c.shotName) await shot(c.shotName);

    // Tab -> фокус на «Стоп» -> удержание (repeat: true) -> однократное срабатывание от Enter/Space
    await dispatchKey(command, 'Tab', 'Tab', 9);
    assert.equal(await evaluate('document.activeElement?.id'), 'avatar-pc-mic', `Tab не перевёл фокус на Стоп при ${c.w}×${c.h}@${c.dpr}`);
    if (c.key === 'Enter') {
      await dispatchKey(command, 'Enter', 'Enter', 13, { type: 'keyDown' });
      await dispatchKey(command, 'Enter', 'Enter', 13, { type: 'keyDown', repeat: true });
      await dispatchKey(command, 'Enter', 'Enter', 13, { type: 'keyUp' });
    } else {
      await dispatchKey(command, ' ', 'Space', 32, { type: 'keyDown' });
      await dispatchKey(command, ' ', 'Space', 32, { type: 'keyDown', repeat: true });
      await dispatchKey(command, ' ', 'Space', 32, { type: 'keyUp' });
    }
    await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "idle" && document.getElementById("avatar-pc").dataset.mic === "false"'), `stopped by ${c.key}`);
    await wait(80);
    assert.deepEqual(await evaluate('window.__log'), ['stop', 'mic:false'], `Ожидалось однократное срабатывание при ${c.w}×${c.h}@${c.dpr}: ${JSON.stringify(await evaluate('window.__log'))}`);
    t.diagnostic(`MATRIX OK ${c.model}-${c.kind}-${c.pose} ${c.w}x${c.h}@${c.dpr} stop=${Math.round(geom.stop.w)}x${Math.round(geom.stop.h)} bar=${Math.round(geom.bar.w)}x${Math.round(geom.bar.h)}`);
  }
});

test('PC05 · 4) Смена режима между наведением, нажатием и отпусканием при перехвате управления', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const { command, evaluate, navigate, setViewport } = await openEdgeStable(t, makeAvatarFixture(null), SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), 'avatar ready');

  const centerOfMic = async () => evaluate(`(() => {
    const r = document.getElementById('avatar-pc-mic').getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);

  // A) pointerdown в working -> перехват active=false -> mouseReleased/click не должен включить микрофон.
  await evaluate(`
    window.__log = [];
    window.__state = { mic: false, active: true };
    avatarController.receive({ type: 'avatar.overlay', controls: { mic: false, active: true } });
    true;
  `);
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working"'), 'case A working');
  let xy = await centerOfMic();
  await trustedMouse(command, 'mouseMoved', xy.x, xy.y, 'none', 0);
  await trustedMouse(command, 'mousePressed', xy.x, xy.y, 'left', 1);
  await evaluate("window.__state.active = false; avatarController.receive({ type: 'avatar.overlay', controls: { active: false } });");
  await trustedMouse(command, 'mouseReleased', xy.x, xy.y, 'left', 1);
  await wait(120);
  assert.deepEqual(await evaluate('window.__log'), [], 'A: клик по бывшей кнопке Стоп не должен включать микрофон');

  // B) keydown Space в working -> перехват active=false до keyup -> не должен включить микрофон.
  await evaluate(`
    window.__log = [];
    window.__state = { mic: false, active: true };
    avatarController.receive({ type: 'avatar.overlay', controls: { mic: false, active: true } });
    document.getElementById('avatar-pc-mic').focus();
    true;
  `);
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working"'), 'case B working');
  await dispatchKey(command, ' ', 'Space', 32, { type: 'keyDown' });
  await evaluate("window.__state.active = false; avatarController.receive({ type: 'avatar.overlay', controls: { active: false } });");
  await dispatchKey(command, ' ', 'Space', 32, { type: 'keyUp' });
  await wait(120);
  assert.deepEqual(await evaluate('window.__log'), [], 'B: Space после перехвата между keydown и keyup не должен включать микрофон');

  // C) pointerdown в working (без mic) -> переключение на mic=true, active=false до release -> должен ВЫКЛЮЧИТЬ микрофон, не включать заново.
  await evaluate(`
    window.__log = [];
    window.__state = { mic: false, active: true };
    avatarController.receive({ type: 'avatar.overlay', controls: { mic: false, active: true } });
    true;
  `);
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working"'), 'case C working');
  xy = await centerOfMic();
  await trustedMouse(command, 'mouseMoved', xy.x, xy.y, 'none', 0);
  await trustedMouse(command, 'mousePressed', xy.x, xy.y, 'left', 1);
  await evaluate("window.__state = { mic: true, active: false }; avatarController.receive({ type: 'avatar.overlay', controls: { mic: true, active: false } });");
  await trustedMouse(command, 'mouseReleased', xy.x, xy.y, 'left', 1);
  await wait(120);
  assert.deepEqual(await evaluate('window.__log'), ['mic:false'], 'C: при смене на listening во время клика нужно выключить микрофон');

  // D) ДЕФЕКТ-ПРОВЕРКА: перехват из working+listening двумя раздельными событиями: {active:false}, затем {mic:false},
  // затем наведение и клик в течение <450 мс не должны случайно включить микрофон!
  const raceDefects = [];
  await evaluate(`
    window.__log = [];
    window.__state = { mic: true, active: true };
    avatarController.receive({ type: 'avatar.overlay', controls: { mic: true, active: true } });
    true;
  `);
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working" && document.getElementById("avatar-pc").dataset.mic === "true"'), 'case D working+mic');
  await evaluate(`
    window.__state = { mic: false, active: false };
    avatarController.receive({ type: 'avatar.overlay', controls: { active: false } });
    avatarController.receive({ type: 'avatar.overlay', controls: { mic: false } });
    true;
  `);
  xy = await centerOfMic();
  await trustedMouse(command, 'mouseMoved', xy.x, xy.y, 'none', 0);
  await trustedMouse(command, 'mousePressed', xy.x, xy.y, 'left', 1);
  await trustedMouse(command, 'mouseReleased', xy.x, xy.y, 'left', 1);
  await wait(120);
  const logD = await evaluate('window.__log');
  if (logD.length) {
    raceDefects.push(`DEFECT stopUntil-split: после {active:false} -> {mic:false} первый клик в первые 450 мс случайно включил микрофон: ${JSON.stringify(logD)}`);
  }

  // E) ДЕФЕКТ-ПРОВЕРКА: клавиатурный Enter в первые <450 мс после перехвата active=true -> active=false
  // (onkeydown не учитывает stopUntil).
  await evaluate(`
    window.__log = [];
    window.__state = { mic: false, active: true };
    avatarController.receive({ type: 'avatar.overlay', controls: { mic: false, active: true } });
    document.getElementById('avatar-pc-mic').focus();
    true;
  `);
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working"'), 'case E working');
  await evaluate("window.__state.active = false; avatarController.receive({ type: 'avatar.overlay', controls: { active: false } });");
  await dispatchKey(command, 'Enter', 'Enter', 13);
  await wait(120);
  const logE = await evaluate('window.__log');
  if (logE.length) {
    raceDefects.push(`DEFECT stopUntil-keyboard: Enter в первые 450 мс после перехвата случайно включил микрофон: ${JSON.stringify(logE)}`);
  }
  assert.deepEqual(raceDefects, [], raceDefects.join('\n'));

  // F) Повторное осознанное нажатие ПОСЛЕ поглощённого первого клика включает микрофон сразу.
  await evaluate(`
    window.__log = [];
    window.__state = { mic: false, active: true };
    avatarController.receive({ type: 'avatar.overlay', controls: { mic: false, active: true } });
    true;
  `);
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working"'), 'case F working');
  await evaluate("window.__state.active = false; avatarController.receive({ type: 'avatar.overlay', controls: { active: false } });");
  await dispatchKey(command, 'Enter', 'Enter', 13);
  await wait(60);
  assert.deepEqual(await evaluate('window.__log'), [], 'F: первый Enter должен быть поглощён');
  await dispatchKey(command, 'Enter', 'Enter', 13);
  await until(() => evaluate('window.__state.mic === true'), 'F: второй осознанный Enter включает микрофон');
  assert.deepEqual(await evaluate('window.__log'), ['mic:true']);
});
