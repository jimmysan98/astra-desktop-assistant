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
const SHOTS_DIR = process.env.ASTRA_TEST_SHOTS_DIR || join(ROOT_DIR, 'COORDINATION', 'qa-pc04-helium');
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
  t.after(() => {
    for (const s of sockets) s.destroy();
    server.closeAllConnections?.();
    server.close();
  });
  return { url: `ws://127.0.0.1:${server.address().port}/v1`, received, send };
}

function installAvatarFixture() {
  window.__log = [];
  window.__state = { mic: false, active: false };
  window.__overrides = {
    openResult: true,
    openThrows: false,
    micResult: true,
    micThrows: false,
    stopThrows: false,
    delayStateMs: 0,
    pendingStateResolvers: [],
    holdEvents: [],
    wsCalls: 0,
  };
  const push = (item) => window.__log.push(item);
  window.pywebview = {
    api: {
      get_avatar: async () => ({ kind: '2.5d', model: 'kujira' }),
      get_overlay_state: async () => ({
        visible: true,
        anchor: 'free',
        pose: 'standing',
        viewport: [0, 56 / 656, 1, 600 / 656],
        seat_lift: 0,
      }),
      get_avatar_pc_state: async () => {
        if (window.__overrides.delayStateMs < 0) {
          return await new Promise((resolve) => window.__overrides.pendingStateResolvers.push(resolve));
        }
        return { ...window.__state };
      },
      open_avatar_pc: async () => {
        push('open_avatar_pc');
        if (window.__overrides.openThrows) throw new Error('bridge error');
        return window.__overrides.openResult;
      },
      on_avatar_click: async () => {
        push('on_avatar_click');
      },
      toggle_offline_stt: async (enabled) => {
        push(`toggle_offline_stt:${enabled}`);
        if (window.__overrides.micThrows) throw new Error('mic error');
        if (!window.__overrides.micResult) return false;
        window.__state.mic = enabled;
        return true;
      },
      stop_pc_control: async () => {
        push('stop_pc_control');
        if (window.__overrides.stopThrows) throw new Error('stop error');
        window.__state.active = false;
        return true;
      },
      hold_avatar: async (value) => {
        window.__overrides.holdEvents.push(Boolean(value));
      },
      set_avatar_anchor: async (action) => {
        push(`anchor:${action}`);
        return {};
      },
      move_avatar: async () => true,
    },
  };
}

function makeDashboardFixture(wsUrl) {
  return `(() => {
    window.__wsSent = [];
    window.__pcMock = { wsUrl: ${JSON.stringify(wsUrl)}, active: false };
    window.pywebview = {
      api: {
        get_ws_config: async () => ({ url: window.__pcMock.wsUrl, token: 'test-token-only' }),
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
        new_conversation: async () => ({ id: 'thread-pc04-1' }),
        prepare_chat_file: async (name) => ({ token: 'a'.repeat(32), name, size: 12, kind: 'text', excerpt: 'synthetic' }),
        remove_chat_file: async () => true,
        resolve_pc_review: async () => true,
        pc_preview: async () => null,
        stop_pc_control: async () => true,
      },
    };
  })()`;
}

async function trustedMouse(command, type, x, y, button = 'none', clickCount = 1) {
  await command('Input.dispatchMouseEvent', { type, x, y, button, clickCount });
}

async function pressSelector(command, evaluate, sel, button = 'left') {
  const xy = await evaluate(`(() => {
    const el = document.querySelector(${JSON.stringify(sel)});
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
  })()`);
  assert.ok(xy.w > 0 && xy.h > 0, `Элемент ${sel} имеет нулевой размер`);
  await trustedMouse(command, 'mouseMoved', xy.x, xy.y, 'none', 0);
  await trustedMouse(command, 'mousePressed', xy.x, xy.y, button, 1);
  await trustedMouse(command, 'mouseReleased', xy.x, xy.y, button, 1);
  return xy;
}

async function hoverSelector(command, evaluate, sel) {
  const xy = await evaluate(`(() => {
    const el = document.querySelector(${JSON.stringify(sel)});
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  await trustedMouse(command, 'mouseMoved', xy.x, xy.y, 'none', 0);
  await wait(80);
  return xy;
}

async function measureBarGeometry(evaluate, label) {
  return await evaluate(`(() => {
    const bar = document.getElementById('avatar-pc');
    const hide = document.getElementById('avatar-pc-hide');
    const open = document.getElementById('avatar-pc-open');
    const mic = document.getElementById('avatar-pc-mic');
    const surf = document.getElementById('canvas-container');
    const img = open.querySelector('img');
    const span = open.querySelector('span');
    const br = bar.getBoundingClientRect();
    const hr = hide.getBoundingClientRect();
    const sr = surf.getBoundingClientRect();
    const head = window.avatar?.getViewer?.()?.headBounds || null;
    const headY = head ? sr.top + head.y * sr.height : null;
    const headTop = head ? sr.top + (head.y - head.ry) * sr.height : null;
    return {
      label: ${JSON.stringify(label)},
      hidden: bar.hidden,
      mode: bar.dataset.mode,
      compact: bar.classList.contains('compact'),
      text: span.textContent,
      imgLoaded: img.complete && img.naturalWidth > 0,
      imgSize: [img.naturalWidth, img.naturalHeight],
      bar: { l: br.left, t: br.top, r: br.right, b: br.bottom, w: br.width, h: br.height },
      hide: { l: hr.left, t: hr.top, r: hr.right, b: hr.bottom, opacity: getComputedStyle(hide).opacity, pe: getComputedStyle(hide).pointerEvents },
      openSize: [open.getBoundingClientRect().width, open.getBoundingClientRect().height],
      micSize: [mic.getBoundingClientRect().width, mic.getBoundingClientRect().height],
      surface: { l: sr.left, t: sr.top, r: sr.right, b: sr.bottom, w: sr.width, h: sr.height },
      head,
      headY,
      headTop,
      viewport: [innerWidth, innerHeight],
      insideBar: br.left >= 0 && br.right <= innerWidth && br.top >= 0 && br.bottom <= innerHeight,
      insideHide: hr.left >= 0 && hr.right <= innerWidth && hr.top >= 0 && hr.bottom <= innerHeight,
      aboveHeadCenter: headY === null || br.bottom < headY,
      aboveHeadTop: headTop === null || br.bottom <= headTop + 2,
      containerStyle: {
        top: document.getElementById('app-container').style.top,
        left: document.getElementById('app-container').style.left,
        width: document.getElementById('app-container').style.width,
        height: document.getElementById('app-container').style.height,
        lift: document.getElementById('app-container').style.getPropertyValue('--figure-offset'),
        scale: document.getElementById('app-container').style.getPropertyValue('--seat-scale'),
      },
    };
  })()`);
}

test('PC04 · 1) Обычная, голосовая и активная панели, волны, кнопки, сворачивание и фокус', { skip: !existsSync(edge), timeout: 90000 }, async (t) => {
  const { command, evaluate, navigate, setViewport, shot } = await openEdgeStable(t, installAvatarFixture, SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), 'avatar ready and pc bar visible');
  // Контрастный тёмный фон только для читаемости снимков изолированного тестового окна.
  await evaluate("document.body.style.setProperty('background', '#181c24', 'important')");

  // Обычная панель (idle)
  const idleGeo = await measureBarGeometry(evaluate, 'kujira-2.5d-idle');
  assert.equal(idleGeo.mode, 'idle');
  assert.equal(idleGeo.text, 'Управление ПК');
  assert.equal(idleGeo.imgLoaded, true, 'Иконка astra-v2.png не загрузилась');
  assert.equal(idleGeo.insideBar, true, JSON.stringify(idleGeo));
  assert.equal(idleGeo.aboveHeadCenter, true, JSON.stringify(idleGeo));
  await hoverSelector(command, evaluate, '#avatar-pc-open');
  const hoverHide = await evaluate(`({
    opacity: getComputedStyle(document.getElementById('avatar-pc-hide')).opacity,
    pe: getComputedStyle(document.getElementById('avatar-pc-hide')).pointerEvents,
    rect: document.getElementById('avatar-pc-hide').getBoundingClientRect().toJSON(),
  })`);
  assert.equal(hoverHide.opacity, '1');
  assert.equal(hoverHide.pe, 'auto');
  assert.ok(hoverHide.rect.right <= 420 && hoverHide.rect.top >= 0, JSON.stringify(hoverHide.rect));
  await shot('pc04-idle-hover');
  await trustedMouse(command, 'mouseMoved', 5, 520, 'none', 0);
  await wait(80);
  await shot('pc04-idle');

  // Клик «Управление ПК» -> open_avatar_pc
  await pressSelector(command, evaluate, '#avatar-pc-open');
  assert.deepEqual(await evaluate('window.__log'), ['open_avatar_pc']);

  // Проверка реакции при недоступном чате (false и reject)
  await evaluate('window.__overrides.openResult = false;');
  await pressSelector(command, evaluate, '#avatar-pc-open');
  await until(() => evaluate('document.getElementById("reaction").textContent.includes("Чат недоступен")'), 'chat unavailable toast');
  await evaluate('window.__overrides.openResult = true; window.__overrides.openThrows = true;');
  await pressSelector(command, evaluate, '#avatar-pc-open');
  await evaluate('window.__overrides.openThrows = false; window.__log = [];');

  // Сворачивание и раскрытие + фокус на кнопке
  await hoverSelector(command, evaluate, '#avatar-pc');
  await pressSelector(command, evaluate, '#avatar-pc-hide');
  const compactState = await evaluate(`({
    compact: document.getElementById('avatar-pc').classList.contains('compact'),
    activeEl: document.activeElement?.id,
    micDisplay: getComputedStyle(document.getElementById('avatar-pc-mic')).display,
    spanDisplay: getComputedStyle(document.querySelector('#avatar-pc-open span')).display,
    hideDisplay: getComputedStyle(document.getElementById('avatar-pc-hide')).display,
    width: document.getElementById('avatar-pc').getBoundingClientRect().width,
  })`);
  assert.equal(compactState.compact, true);
  assert.equal(compactState.activeEl, 'avatar-pc-open');
  assert.equal(compactState.micDisplay, 'none');
  assert.equal(compactState.spanDisplay, 'none');
  assert.equal(compactState.hideDisplay, 'none');
  assert.equal(compactState.width, 40);
  await until(() => evaluate('document.getElementById("reaction").hidden'), 'reaction bubble cleared', 3000).catch(() => {});
  await shot('pc04-compact');

  // Автоматическое раскрытие при получении listening: true
  await evaluate("window.__state.mic = true; avatarController.receive({ type: 'avatar.overlay', controls: { mic: true } });");
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "listening"'), 'auto-expand listening');
  assert.equal(await evaluate('document.getElementById("avatar-pc").classList.contains("compact")'), false);
  await evaluate("window.__state.mic = false; avatarController.receive({ type: 'avatar.overlay', controls: { mic: false } });");
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "idle"'), 'return idle');
  assert.equal(await evaluate('document.getElementById("avatar-pc").classList.contains("compact")'), true, 'После выключения микрофона свёрнутый режим восстанавливается');

  // Раскрытие кликом по компактной кнопке
  await pressSelector(command, evaluate, '#avatar-pc-open');
  assert.equal(await evaluate('document.getElementById("avatar-pc").classList.contains("compact")'), false);
  assert.deepEqual(await evaluate('window.__log'), [], 'Раскрытие не должно открывать чат');

  // Проверка :focus-visible при клавиатурной навигации
  await evaluate('document.getElementById("avatar-pc-open").focus();');
  await command('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Tab', code: 'Tab', windowsVirtualKeyCode: 9 });
  await command('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Tab', code: 'Tab', windowsVirtualKeyCode: 9 });
  await wait(80);
  const focusInfo = await evaluate(`(() => {
    const el = document.activeElement;
    const cs = getComputedStyle(el);
    return { id: el?.id, outlineStyle: cs.outlineStyle, outlineWidth: cs.outlineWidth, hideOpacity: getComputedStyle(document.getElementById('avatar-pc-hide')).opacity };
  })()`);
  assert.equal(focusInfo.id, 'avatar-pc-mic');
  assert.equal(focusInfo.hideOpacity, '1', 'При :focus-within кнопка сворачивания должна появляться');

  // Включение микрофона доверенным кликом -> голосовая панель + волна + граничные значения level
  await pressSelector(command, evaluate, '#avatar-pc-mic');
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "listening"'), 'listening mode');
  await evaluate(`
    for (let i = 0; i < 41; i++) {
      avatarController.receive({
        type: 'avatar.overlay',
        controls: { level: (0.2 + 0.78 * Math.sin(i * 0.25) ** 2) * Math.abs(Math.sin(i * 3.4)) },
      });
    }
    avatarController.receive({ type: 'avatar.overlay', controls: { level: NaN } });
    avatarController.receive({ type: 'avatar.overlay', controls: { level: -5 } });
    avatarController.receive({ type: 'avatar.overlay', controls: { level: 9 } });
    true;
  `);
  const waveInfo = await evaluate(`(() => {
    const w = document.getElementById('avatar-pc-wave');
    const p = w.querySelector('path');
    return {
      waveDisplay: getComputedStyle(w).display,
      spanDisplay: getComputedStyle(document.querySelector('#avatar-pc-open span')).display,
      micSvgDisplay: getComputedStyle(document.querySelector('#avatar-pc-mic svg')).display,
      hideDisplay: getComputedStyle(document.getElementById('avatar-pc-hide')).display,
      bboxH: p.getBBox().height,
      hasNaN: p.getAttribute('d').includes('NaN'),
      micTitle: document.getElementById('avatar-pc-mic').title,
    };
  })()`);
  assert.equal(waveInfo.waveDisplay, 'block');
  assert.equal(waveInfo.spanDisplay, 'none');
  assert.equal(waveInfo.micSvgDisplay, 'none');
  assert.equal(waveInfo.hideDisplay, 'none');
  assert.equal(waveInfo.hasNaN, false);
  assert.ok(waveInfo.bboxH > 8, JSON.stringify(waveInfo));
  assert.equal(waveInfo.micTitle, 'Выключить микрофон');
  await trustedMouse(command, 'mouseMoved', 5, 520, 'none', 0);
  await shot('pc04-voice');

  // Клик по панели во время прослушивания -> on_avatar_click (не open_avatar_pc)
  await evaluate('window.__log = [];');
  await pressSelector(command, evaluate, '#avatar-pc-open');
  assert.deepEqual(await evaluate('window.__log'), ['on_avatar_click']);

  // Активная панель (working без микрофона)
  await evaluate("window.__state = { mic: false, active: true }; avatarController.receive({ type: 'avatar.overlay', controls: { mic: false, active: true } });");
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working"'), 'working mode');
  const workInfo = await evaluate(`({
    text: document.querySelector('#avatar-pc-open span').textContent,
    waveDisplay: getComputedStyle(document.getElementById('avatar-pc-wave')).display,
    micTitle: document.getElementById('avatar-pc-mic').title,
    hideDisplay: getComputedStyle(document.getElementById('avatar-pc-hide')).display,
  })`);
  assert.equal(workInfo.text, 'Астра управляет ПК');
  assert.equal(workInfo.waveDisplay, 'none');
  assert.equal(workInfo.micTitle, 'Остановить задачу');
  assert.equal(workInfo.hideDisplay, 'none');
  await shot('pc04-working');

  // Кнопка остановки при active=true, mic=false вызывает ТОЛЬКО stop_pc_control (не включает микрофон!)
  await evaluate('window.__log = [];');
  await pressSelector(command, evaluate, '#avatar-pc-mic');
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "idle"'), 'stopped working');
  assert.deepEqual(await evaluate('window.__log'), ['stop_pc_control']);

  // Активная панель + микрофон одновременно (working + listening)
  await evaluate("window.__state = { mic: true, active: true }; avatarController.receive({ type: 'avatar.overlay', controls: { mic: true, active: true } });");
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working" && document.getElementById("avatar-pc-mic").title.includes("выключить микрофон")'), 'working+listening');
  const bothInfo = await evaluate(`({
    mode: document.getElementById('avatar-pc').dataset.mode,
    text: document.querySelector('#avatar-pc-open span').textContent,
    waveDisplay: getComputedStyle(document.getElementById('avatar-pc-wave')).display,
    micTitle: document.getElementById('avatar-pc-mic').title,
  })`);
  assert.equal(bothInfo.micTitle, 'Остановить задачу и выключить микрофон');
  assert.equal(bothInfo.waveDisplay, 'block', 'При включённом микрофоне должна оставаться видна волна');
  await shot('pc04-working-listening');
  t.diagnostic(`INFO working+listening: mode=${bothInfo.mode}, text="${bothInfo.text}", waveDisplay=${bothInfo.waveDisplay}`);

  // Остановка обоих режимов одним кликом
  await evaluate('window.__log = [];');
  await pressSelector(command, evaluate, '#avatar-pc-mic');
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "idle"'), 'stopped both');
  assert.deepEqual(await evaluate('window.__log'), ['stop_pc_control', 'toggle_offline_stt:false']);
});

test('PC04 · 2) Безопасность микрофона: запрет программного старта, сбой stop/mic и гонки sync()', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const { command, evaluate, navigate, setViewport } = await openEdgeStable(t, installAvatarFixture, SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), 'avatar ready');

  // Запрет программного старта микрофона (click(), MouseEvent, KeyboardEvent Enter/Space)
  await evaluate(`
    const mic = document.getElementById('avatar-pc-mic');
    mic.click();
    mic.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    mic.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    mic.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true }));
    true;
  `);
  await wait(120);
  assert.deepEqual(await evaluate('window.__log'), [], 'Программный клик/событие не должны включать микрофон');
  assert.equal(await evaluate('document.getElementById("avatar-pc").dataset.mode'), 'idle');

  // Отказ бэкенда toggle_offline_stt(true) -> false / reject не оставляют панель в listening
  await evaluate('window.__overrides.micResult = false; window.__log = [];');
  await pressSelector(command, evaluate, '#avatar-pc-mic');
  await wait(120);
  assert.equal(await evaluate('document.getElementById("avatar-pc").dataset.mode'), 'idle');
  assert.equal(await evaluate('document.getElementById("avatar-pc-mic").disabled'), false);
  await evaluate('window.__overrides.micResult = true; window.__overrides.micThrows = true;');
  await pressSelector(command, evaluate, '#avatar-pc-mic');
  await wait(120);
  assert.equal(await evaluate('document.getElementById("avatar-pc").dataset.mode'), 'idle');
  assert.equal(await evaluate('document.getElementById("avatar-pc-mic").disabled'), false);
  await evaluate('window.__overrides.micThrows = false;');

  // Гонка sync(): устаревший get_avatar_pc_state({mic:true}) после overlay({mic:false}) не должен включить listening
  await evaluate(`
    window.__overrides.delayStateMs = -1;
    window.__state = { mic: false, active: false };
    window.__staleSync = avatarController.pcBar.sync();
    true;
  `);
  await wait(40);
  await evaluate("avatarController.receive({ type: 'avatar.overlay', controls: { mic: false, active: false } });");
  await evaluate(`
    for (const r of window.__overrides.pendingStateResolvers.splice(0)) r({ mic: true, active: false });
    window.__overrides.delayStateMs = 0;
    true;
  `);
  await wait(120);
  assert.equal(await evaluate('document.getElementById("avatar-pc").dataset.mode'), 'idle', 'Устаревший ответ sync() не должен ложно включать микрофон');

  // ДЕФЕКТ-ПРОВЕРКА: при active=true && mic=true и исключении stop_pc_control() микрофон ВСЁ РАВНО должен выключаться!
  await evaluate(`
    window.__log = [];
    window.__state = { mic: true, active: true };
    window.__overrides.stopThrows = true;
    avatarController.receive({ type: 'avatar.overlay', controls: { mic: true, active: true } });
    true;
  `);
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working"'), 'active+mic before stop error');
  await pressSelector(command, evaluate, '#avatar-pc-mic');
  await wait(150);
  const afterStopFail = await evaluate('({ log: window.__log, state: window.__state, mode: document.getElementById("avatar-pc").dataset.mode })');
  assert.ok(
    afterStopFail.log.includes('toggle_offline_stt:false'),
    `При ошибке stop_pc_control() кнопка остановки не выключила микрофон (mic остался true): ${JSON.stringify(afterStopFail)}`,
  );
});

test('PC04 · 3) Контекстное меню, fullscreen, скрытие/возврат и pagehide/pageshow', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const { command, evaluate, navigate, setViewport, shot } = await openEdgeStable(t, installAvatarFixture, SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), 'avatar ready');
  await evaluate("document.body.style.setProperty('background', '#181c24', 'important')");

  // Правый клик по панели НЕ открывает #avatar-menu
  await pressSelector(command, evaluate, '#avatar-pc-open', 'right');
  await wait(80);
  assert.equal(await evaluate('document.getElementById("avatar-menu").hidden'), true, 'Правый клик по панели не должен открывать меню персонажа');
  assert.equal(await evaluate('document.getElementById("avatar-pc").hidden'), false);

  // Правый клик по персонажу открывает #avatar-menu и визуально прячет #avatar-pc
  await trustedMouse(command, 'mouseMoved', 210, 380, 'none', 0);
  await trustedMouse(command, 'mousePressed', 210, 380, 'right', 1);
  await trustedMouse(command, 'mouseReleased', 210, 380, 'right', 1);
  await until(() => evaluate('!document.getElementById("avatar-menu").hidden'), 'context menu open');
  assert.equal(await evaluate('getComputedStyle(document.getElementById("avatar-pc")).display'), 'none');
  await shot('pc04-context-menu');

  // Закрытие меню через Escape возвращает панель
  await command('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await command('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await until(() => evaluate('document.getElementById("avatar-menu").hidden && getComputedStyle(document.getElementById("avatar-pc")).display === "flex"'), 'bar restored after menu');

  // hold_avatar(true/false) при наведении и уходе с панели
  await evaluate('window.__overrides.holdEvents = [];');
  await hoverSelector(command, evaluate, '#avatar-pc-open');
  await trustedMouse(command, 'mouseMoved', 5, 520, 'none', 0);
  await wait(80);
  assert.deepEqual(await evaluate('window.__overrides.holdEvents'), [true, false]);

  // Исчезновение в fullscreen и возврат
  await evaluate('window.__overrides.holdEvents = []; avatarController.applyOverlayState({ fullscreen: true });');
  assert.equal(await evaluate('document.getElementById("avatar-pc").hidden'), true);
  await evaluate('avatarController.applyOverlayState({ fullscreen: false });');
  await until(() => evaluate('!document.getElementById("avatar-pc").hidden'), 'bar restored after fullscreen');

  // Скрытие (visible: false) и возврат (visible: true)
  await evaluate('avatarController.applyOverlayState({ visible: false });');
  assert.equal(await evaluate('document.getElementById("avatar-pc").hidden'), true);
  await evaluate('avatarController.applyOverlayState({ visible: true });');
  await until(() => evaluate('!document.getElementById("avatar-pc").hidden'), 'bar restored after visible');

  // pagehide / pageshow
  await evaluate("window.dispatchEvent(new Event('pagehide'));");
  assert.equal(await evaluate('document.getElementById("avatar-pc").hidden'), true);
  await evaluate("window.dispatchEvent(new Event('pageshow'));");
  await until(() => evaluate('!document.getElementById("avatar-pc").hidden'), 'bar restored after pageshow');
});

test('PC04 · 4) Все модели (обе Kujira + локальная VRM) во всех позах с viewport и seat_lift', { skip: !existsSync(edge), timeout: 120000 }, async (t) => {
  const { command, evaluate, navigate, setViewport, shot } = await openEdgeStable(t, installAvatarFixture, SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), 'initial avatar ready');
  await evaluate("document.body.style.setProperty('background', '#181c24', 'important')");

  const cases = [
    ['2.5d', 'kujira', 'standing', [0, 56 / 656, 1, 600 / 656], 0],
    ['2.5d', 'kujira', 'walking', [0, 56 / 656, 1, 600 / 656], 0],
    ['2.5d', 'kujira', 'sitting', [0.2, 0.48, 0.55, 0.52], 0.21],
    ['2.5d', 'kujira', 'lying', [0.1, 0.52, 0.85, 0.33], 0],
    ['2d', 'kujira', 'standing', [0, 56 / 656, 1, 600 / 656], 0],
    ['2d', 'kujira', 'walking', [0, 56 / 656, 1, 600 / 656], 0],
    ['2d', 'kujira', 'sitting', [0.2, 0.48, 0.55, 0.52], 0.21],
    ['2d', 'kujira', 'lying', [0.1, 0.52, 0.85, 0.33], 0],
    ...(HAS_WHITE_VRM ? [
      ['3d', 'white-haired-girl', 'standing', [0, 56 / 656, 1, 600 / 656], 0],
      ['3d', 'white-haired-girl', 'walking', [0, 56 / 656, 1, 600 / 656], 0],
      ['3d', 'white-haired-girl', 'sitting', [0.15, 0.4, 0.65, 0.6], 0.12],
      ['3d', 'white-haired-girl', 'lying', [0.15, 0.4, 0.65, 0.6], 0.12], // должен откатиться к sitting
    ] : []),
  ];

  const report = [];
  for (const [kind, model, pose, viewport, seatLift] of cases) {
    await evaluate(`avatarController.loadModel(${JSON.stringify({ kind, model, pose })})`);
    await evaluate(`avatarController.applyOverlayState(${JSON.stringify({ pose, viewport, seat_lift: seatLift })})`);
    await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), `${kind}-${model}-${pose}`);
    await wait(240);
    // Дожидаемся кадра и проверяем границы панели и кнопки сворачивания при hover
    await hoverSelector(command, evaluate, '#avatar-pc-open');
    const actualPose = await evaluate('window.avatar.getPose()');
    if (model !== 'kujira' && pose === 'lying') {
      assert.equal(actualPose, 'sitting', 'VRM должна откатиться с lying на sitting');
    } else {
      assert.equal(actualPose, pose);
    }
    const geo = await measureBarGeometry(evaluate, `${model}-${kind}-${pose}`);
    report.push(geo);
    await trustedMouse(command, 'mouseMoved', 5, 520, 'none', 0);
    await shot(`pc04-${model}-${kind.replace('.', '')}-${pose}`);
    assert.equal(geo.insideBar, true, `Панель вышла за границы: ${JSON.stringify(geo)}`);
    assert.equal(geo.aboveHeadCenter, true, `Панель перекрыла центр головы: ${JSON.stringify(geo)}`);
    if (!geo.insideHide) {
      t.diagnostic(`DEFECT hide-clipped: ${geo.label} hide=${JSON.stringify(geo.hide)}`);
    }
    if (!geo.aboveHeadTop) {
      t.diagnostic(`DEFECT overlaps-head-top: ${geo.label} bar.b=${geo.bar.b.toFixed(1)} headTop=${geo.headTop?.toFixed(1)}`);
    }
  }
  t.diagnostic(`MATRIX_COUNT=${report.length} HAS_WHITE_VRM=${HAS_WHITE_VRM}`);
  for (const g of report) {
    t.diagnostic(`${g.label}: bar=[${Math.round(g.bar.l)},${Math.round(g.bar.t)}..${Math.round(g.bar.r)},${Math.round(g.bar.b)}] headTop=${g.headTop?.toFixed(1)} headY=${g.headY?.toFixed(1)} hideInside=${g.insideHide} aboveTop=${g.aboveHeadTop}`);
  }
});

test('PC04 · 5) Dashboard обработчик astra-open-pc: фокус поля чата, без автозапуска и граничные случаи', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const ws = await createMockWs(t);
  const { evaluate, navigate, setViewport } = await openEdgeStable(t, makeDashboardFixture(ws.url), SHOTS_DIR);
  await setViewport(1024, 640, 1);
  await navigate('dashboard/dashboard.html');
  await until(() => evaluate('document.querySelector("#agent-status")?.dataset.state === "ready"'), 'dashboard ready');

  // 1) С вкладки настроек при пустом поле -> вкладка home, "ПК, ", фокус, курсор в конце, 0 авто-отправок
  await evaluate("document.querySelector('[data-tab=settings]').click(); document.getElementById('chat-input-text').value = '';");
  await evaluate("window.dispatchEvent(new Event('astra-open-pc'));");
  await wait(120);
  const s1 = await evaluate(`({
    tab: document.querySelector('.nav-tab-btn.active')?.dataset.tab,
    val: document.getElementById('chat-input-text').value,
    focus: document.activeElement?.id,
    sel: [document.getElementById('chat-input-text').selectionStart, document.getElementById('chat-input-text').selectionEnd],
    reviewOpen: document.getElementById('pc-review').open,
  })`);
  assert.equal(s1.tab, 'home');
  assert.equal(s1.val, 'ПК, ');
  assert.equal(s1.focus, 'chat-input-text');
  assert.deepEqual(s1.sel, [4, 4]);
  assert.equal(s1.reviewOpen, false);
  assert.equal(ws.received.filter((m) => m.type === 'chat.send').length, 0, 'Не должно быть автозапуска');

  // 2) Непустой обычный текст -> добавляется префикс "ПК, " без дублирования при повторе
  await evaluate("const i = document.getElementById('chat-input-text'); i.value = 'открой Блокнот'; window.dispatchEvent(new Event('astra-open-pc'));");
  assert.equal(await evaluate('document.getElementById("chat-input-text").value'), 'ПК, открой Блокнот');
  await evaluate("window.dispatchEvent(new Event('astra-open-pc'));");
  assert.equal(await evaluate('document.getElementById("chat-input-text").value'), 'ПК, открой Блокнот');
  assert.equal(ws.received.filter((m) => m.type === 'chat.send').length, 0);

  // 3) При активном вложении -> не перезаписывает поле, показывает предупреждение
  await evaluate(`
    const dt = new DataTransfer();
    dt.items.add(new File(['synthetic'], 'note.txt', { type: 'text/plain' }));
    const fi = document.getElementById('chat-file-picker');
    if (fi) { fi.files = dt.files; fi.dispatchEvent(new Event('change', { bubbles: true })); }
    document.getElementById('chat-input-text').value = 'черновик';
    true;
  `);
  const hasFile = await until(
    () => evaluate('document.getElementById("chat-files")?.textContent.includes("note.txt")'),
    'attachment chip',
    4000,
  ).then(() => true).catch(() => false);
  if (hasFile) {
    await evaluate("window.dispatchEvent(new Event('astra-open-pc'));");
    await wait(100);
    assert.equal(await evaluate('document.getElementById("chat-input-text").value'), 'черновик');
    assert.ok(await evaluate('document.body.textContent.includes("Уберите вложения")'));
    // Убираем тестовое вложение перед проверкой шага 4
    await evaluate('document.querySelector("#chat-files button")?.click();');
  } else {
    t.diagnostic('WARN: не удалось прикрепить синтетический файл через #chat-file-picker');
  }
  assert.equal(ws.received.filter((m) => m.type === 'chat.send').length, 0, 'Не должно быть автозапуска при вложении');

  // 4) При pc.active === true (активный запрос ПК) -> вкладка home, без автозапуска и без перезаписи
  ws.send({ v: 1, type: 'chat.user', id: 'pc04active1', text: 'ПК, найди кнопку Печать', local_preview: true });
  await wait(80);
  ws.send({
    v: 1,
    type: 'pc.review',
    id: 'pc04active1',
    token: 'b'.repeat(32),
    windows: ['chrome.exe — Окно'],
    preview: false,
    cloud: 'Сервис DeepSeek (deepseek-flash) получит запрос.',
    description: 'найди кнопку Печать',
  });
  await until(() => evaluate('document.getElementById("pc-review").open'), 'pc-review active');
  await evaluate("document.querySelector('[data-tab=settings]').click(); window.dispatchEvent(new Event('astra-open-pc'));");
  await wait(80);
  const sActive = await evaluate(`({
    tab: document.querySelector('.nav-tab-btn.active')?.dataset.tab,
    reviewOpen: document.getElementById('pc-review').open,
    activeEl: document.activeElement?.id,
  })`);
  assert.equal(sActive.tab, 'home');
  assert.equal(sActive.reviewOpen, true);
  assert.equal(ws.received.filter((m) => m.type === 'chat.send').length, 0);
  t.diagnostic(`INFO astra-open-pc (pc.active=true): tab=${sActive.tab}, reviewOpen=${sActive.reviewOpen}, activeEl=${sActive.activeEl}`);
});
