import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { existsSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as wait } from 'node:timers/promises';
import { openEdge, edge, until } from './dashboard_edge.mjs';

const ROOT_DIR = fileURLToPath(new URL('../', import.meta.url));
const SHOTS_DIR = process.env.ASTRA_TEST_SHOTS_DIR || join(ROOT_DIR, 'COORDINATION', 'qa-pc07-helium');
const HAS_WHITE_VRM = existsSync(join(ROOT_DIR, 'ui', 'avatar', 'assets', 'models', 'White_Haired_Girl.vrm'));

const SHORT_PHRASE = 'Привет, я готова помочь.';
const LONG_PHRASE = 'Сейчас я проверю открытое окно, дождусь вашего подтверждения на экране и только после этого выполню выбранное вами действие, сохраняя возможность мгновенной остановки.';
const SECOND_PHRASE = 'Вторая фраза заменяет первую.';

const IGNORE_SELECTORS = [
  '#status-badge',
  '#avatar-pc',
  '#avatar-menu',
  '#loading-overlay',
  '#drag-handle',
];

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
  const sent = [];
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
    sent.push(obj);
    const body = Buffer.from(JSON.stringify(obj), 'utf8');
    let hdr;
    if (body.length < 126) hdr = Buffer.from([0x81, body.length]);
    else if (body.length < 65536) hdr = Buffer.from([0x81, 126, (body.length >> 8) & 0xff, body.length & 0xff]);
    else throw new Error('Test frame too large');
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
  return { url: `ws://127.0.0.1:${server.address().port}/v1`, received, sent, send, dropAll };
}

function makeAvatarFixture(wsUrl) {
  return `(() => {
    window.__log = [];
    window.__state = { mic: false, active: false };
    window.__xss = null;
    window.pywebview = {
      api: {
        get_ws_config: async () => ({ url: ${JSON.stringify(wsUrl)}, token: 'pc07-test-token' }),
        get_avatar: async () => ({ kind: '2.5d', model: 'kujira' }),
        get_overlay_state: async () => ({
          visible: true,
          anchor: 'free',
          pose: 'standing',
          viewport: [0, 56 / 656, 1, 600 / 656],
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
  })()`;
}

/**
 * Ищет реальный видимый элемент субтитров в DOM (не привязываясь к придуманному id),
 * исключая служебные элементы панели, статуса, меню и загрузки.
 */
async function probeCaptionDOM(evaluate, expectedSnippet = '') {
  return await evaluate(`(() => {
    const ignore = new Set(${JSON.stringify(IGNORE_SELECTORS)});
    const isIgnored = (el) => {
      for (const sel of ignore) {
        const node = document.querySelector(sel);
        if (node && (node === el || node.contains(el))) return true;
      }
      return false;
    };
    const isVisible = (el) => {
      if (!el || el.hidden) return false;
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) return false;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    };
    const snippet = ${JSON.stringify(expectedSnippet)};
    const bar = document.getElementById('avatar-pc');
    const br = bar ? bar.getBoundingClientRect() : null;
    const candidates = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
    let node;
    while ((node = walker.nextNode())) {
      if (node.tagName === 'SCRIPT' || node.tagName === 'STYLE' || isIgnored(node)) continue;
      if (!isVisible(node)) continue;
      const ownText = [...node.childNodes]
        .filter((n) => n.nodeType === Node.TEXT_NODE)
        .map((n) => n.textContent.trim())
        .join(' ')
        .trim();
      const fullText = (node.textContent || '').trim();
      if (!ownText && !fullText) continue;
      const isDedicated = /caption|subtitle|speech|say/i.test(node.id + ' ' + node.className);
      if (isDedicated || (snippet && ownText.includes(snippet))) {
        const r = node.getBoundingClientRect();
        const cs = getComputedStyle(node);
        candidates.push({
          tag: node.tagName.toLowerCase(),
          id: node.id || null,
          cls: typeof node.className === 'string' ? node.className : '',
          text: fullText,
          rect: { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height },
          pointerEvents: cs.pointerEvents,
          role: node.getAttribute('role'),
          ariaLive: node.getAttribute('aria-live'),
          belowBar: br ? r.top >= br.bottom - 2 : null,
          insideViewport: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight,
        });
      }
    }
    const barState = bar ? {
      hidden: bar.hidden,
      mode: bar.dataset.mode,
      mic: bar.dataset.mic,
      compact: bar.classList.contains('compact'),
      rect: { l: br.left, t: br.top, r: br.right, b: br.bottom, w: br.width, h: br.height },
    } : null;
    const reaction = document.getElementById('reaction');
    const reactionVisible = reaction ? isVisible(reaction) : false;
    return {
      candidates,
      matched: snippet ? candidates.filter((c) => c.text.includes(snippet)) : candidates,
      reactionVisible,
      reactionText: reactionVisible ? reaction.textContent.trim() : '',
      barState,
      viewport: [innerWidth, innerHeight],
      dpr: devicePixelRatio,
      xss: window.__xss ?? null,
    };
  })()`);
}

function sendCaption(ws, text, { epoch = 1, interrupted = false } = {}) {
  // Реальный контракт из app/pipeline.py: self.emit("avatar.overlay", caption=dict(epoch=str(epoch), text=text, interrupted=interrupted))
  ws.send({ v: 1, type: 'avatar.overlay', caption: { epoch: String(epoch), text, interrupted } });
}

test('PC07 · 1) Короткая и длинная русская речь под панелью + экранирование XSS', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const ws = await createMockWs(t);
  const { evaluate, navigate, setViewport, shot } = await openEdgeStable(t, makeAvatarFixture(ws.url), SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden && avatarController.stream.state === "ready"'), 'avatar WS ready');
  await evaluate("document.body.style.setProperty('background', '#181c24', 'important')");

  // Короткая фраза
  sendCaption(ws, SHORT_PHRASE, { epoch: 1 });
  await wait(220);
  const shortProbe = await probeCaptionDOM(evaluate, SHORT_PHRASE);
  await shot('pc07-short-phrase');
  t.diagnostic(`SHORT_PROBE=${JSON.stringify({ matched: shortProbe.matched.length, candidates: shortProbe.candidates.length, reaction: shortProbe.reactionText, sentCount: ws.sent.length })}`);
  assert.equal(shortProbe.xss, null);
  assert.ok(
    shortProbe.matched.length > 0,
    `Субтитр короткой произносимой фразы под панелью отсутствует. Ввод=${JSON.stringify(SHORT_PHRASE)}, candidates=${JSON.stringify(shortProbe.candidates)}`,
  );
  const sCap = shortProbe.matched[0];
  assert.equal(sCap.belowBar, true, `Субтитр должен быть под панелью #avatar-pc: ${JSON.stringify(sCap)}`);
  assert.equal(sCap.insideViewport, true, `Субтитр вышел за границы окна: ${JSON.stringify(sCap)}`);

  // Длинная фраза + XSS-проверка
  const xssPhrase = `${LONG_PHRASE} <img src=x onerror="window.__xss=1">`;
  sendCaption(ws, xssPhrase, { epoch: 2 });
  await wait(220);
  const longProbe = await probeCaptionDOM(evaluate, LONG_PHRASE.slice(0, 40));
  const overflowInfo = await evaluate(`(() => {
    const span = document.querySelector('#avatar-caption span');
    if (!span) return null;
    return { clientH: span.clientHeight, scrollH: span.scrollHeight, textLen: span.textContent.length, hasImgTag: !!span.querySelector('img') };
  })()`);
  await shot('pc07-long-phrase');
  t.diagnostic(`LONG_OVERFLOW=${JSON.stringify(overflowInfo)}`);
  assert.equal(longProbe.xss, null, 'XSS через текст субтитра!');
  assert.equal(overflowInfo?.hasImgTag, false, 'HTML-тег <img> не экранирован в субтитре!');
  assert.ok(
    longProbe.matched.length > 0,
    `Субтитр длинной произносимой фразы отсутствует: ${JSON.stringify(longProbe.candidates)}`,
  );
  assert.equal(longProbe.matched[0].belowBar, true);
  assert.equal(longProbe.matched[0].insideViewport, true);
  if (overflowInfo && overflowInfo.scrollH > overflowInfo.clientH + 1) {
    t.diagnostic(`DIAG long-phrase-clipped: scrollH=${overflowInfo.scrollH} > clientH=${overflowInfo.clientH} (max-height: 72px)`);
  }
});

test('PC07 · 2) Смена фразы, отмена и позднее окончание старой реплики', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const ws = await createMockWs(t);
  const { evaluate, navigate, setViewport } = await openEdgeStable(t, makeAvatarFixture(ws.url), SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden && avatarController.stream.state === "ready"'), 'avatar WS ready');

  sendCaption(ws, SHORT_PHRASE, { epoch: 1 });
  await wait(160);
  sendCaption(ws, SECOND_PHRASE, { epoch: 2 });
  await wait(160);
  // Позднее окончание и/или отмена старой реплики epoch=1 НЕ должны стирать epoch=2.
  sendCaption(ws, '', { epoch: 1, interrupted: false });
  sendCaption(ws, '', { epoch: 1, interrupted: true });
  sendCaption(ws, 'Устаревший текст эпохи 1', { epoch: 1, interrupted: false });
  ws.send({ v: 1, type: 'voice.done', id: 'turn-1', epoch: 1, cancelled: false, text: SHORT_PHRASE });
  await wait(160);
  const afterStale = await probeCaptionDOM(evaluate, SECOND_PHRASE);
  assert.ok(
    afterStale.matched.length > 0,
    `Актуальная фраза №2 не отображается после позднего окончания/повтора epoch=1: ${JSON.stringify(afterStale.candidates)}`,
  );
  const staleLeak = await probeCaptionDOM(evaluate, 'Устаревший текст эпохи 1');
  assert.equal(staleLeak.matched.length, 0, 'Поздний текст старой эпохи перезаписал новую реплику!');

  // Отмена текущей реплики epoch=2 обязана скрыть субтитр.
  sendCaption(ws, '', { epoch: 2, interrupted: true });
  ws.send({ v: 1, type: 'voice.done', id: 'turn-2', epoch: 2, cancelled: true, text: '' });
  await wait(160);
  const afterCancel = await probeCaptionDOM(evaluate, SECOND_PHRASE);
  assert.equal(afterCancel.matched.length, 0, `После отмены субтитр не исчез: ${JSON.stringify(afterCancel.matched)}`);
});

test('PC07 · 3) Потеря соединения, скрытие, отключённый звук (volume=0/mute) и ошибка синтеза', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const ws = await createMockWs(t);
  const { evaluate, navigate, setViewport } = await openEdgeStable(t, makeAvatarFixture(ws.url), SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden && avatarController.stream.state === "ready"'), 'avatar WS ready');

  sendCaption(ws, SHORT_PHRASE, { epoch: 1 });
  await wait(160);
  const initial = await probeCaptionDOM(evaluate, SHORT_PHRASE);
  assert.ok(initial.matched.length > 0, `Субтитр не появился до проверок скрытия/разрыва: ${JSON.stringify(initial.candidates)}`);

  // Потеря соединения WS -> субтитр не должен зависать.
  ws.dropAll();
  await until(() => evaluate('avatarController.stream.state === "reconnecting"'), 'WS reconnecting');
  await wait(120);
  const afterDrop = await probeCaptionDOM(evaluate, SHORT_PHRASE);
  assert.equal(afterDrop.matched.length, 0, `После потери WS субтитр остался видимым: ${JSON.stringify(afterDrop.matched)}`);

  // Скрытие (visible: false, fullscreen: true, pagehide)
  await until(() => evaluate('avatarController.stream.state === "ready"'), 'WS reconnected');
  sendCaption(ws, SHORT_PHRASE, { epoch: 2 });
  await wait(120);
  for (const [label, js] of [
    ['visible:false', 'avatarController.applyOverlayState({ visible: false });'],
    ['fullscreen:true', 'avatarController.applyOverlayState({ visible: true, fullscreen: true });'],
    ['pagehide', "avatarController.applyOverlayState({ fullscreen: false }); window.dispatchEvent(new Event('pagehide'));"],
  ]) {
    await evaluate(js);
    await wait(100);
    const hiddenProbe = await probeCaptionDOM(evaluate, SHORT_PHRASE);
    assert.equal(hiddenProbe.barState.hidden, true, `Панель не скрылась при ${label}`);
    assert.equal(hiddenProbe.matched.length, 0, `Субтитр не скрылся при ${label}`);
  }
  await evaluate("window.dispatchEvent(new Event('pageshow')); avatarController.applyOverlayState({ visible: true, fullscreen: false });");
  await until(() => evaluate('!document.getElementById("avatar-pc").hidden && avatarController.stream.state === "ready"'), 'restored');

  // Отключённый звук (volume=0 / mute): pipeline.py отправляет caption(text="", interrupted=True) вместо текста.
  sendCaption(ws, SHORT_PHRASE, { epoch: 3 });
  await wait(100);
  sendCaption(ws, '', { epoch: 3, interrupted: true });
  await wait(140);
  const mutedProbe = await probeCaptionDOM(evaluate, SHORT_PHRASE);
  assert.equal(mutedProbe.matched.length, 0, 'После отключения звука (text="", interrupted=true) субтитр остался видимым');

  // Ошибка синтеза (TTS failure)
  sendCaption(ws, 'Фраза с ошибкой синтеза', { epoch: 4 });
  await wait(120);
  sendCaption(ws, '', { epoch: 4, interrupted: true });
  ws.send({ v: 1, type: 'warning', id: 'cap-err', message: 'Озвучка недоступна. Проверьте голос и устройство вывода.' });
  await wait(160);
  const errProbe = await probeCaptionDOM(evaluate, 'Фраза с ошибкой синтеза');
  assert.equal(errProbe.matched.length, 0, 'После ошибки синтеза субтитр не очистился');
});

test('PC07 · 4) Изоляция: ввод пользователя, OCR и служебные события НЕ становятся субтитрами', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const ws = await createMockWs(t);
  const { evaluate, navigate, setViewport } = await openEdgeStable(t, makeAvatarFixture(ws.url), SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden && avatarController.stream.state === "ready"'), 'avatar WS ready');

  const forbidden = [
    ['chat.user', { v: 1, type: 'chat.user', id: 'u1', text: 'СЕКРЕТ_ВВОД_ПОЛЬЗОВАТЕЛЯ' }],
    ['ocr.text', { v: 1, type: 'ocr.text', id: 'o1', text: 'СЕКРЕТ_OCR_ОКНА' }],
    ['chat.screen', { v: 1, type: 'chat.screen', id: 's1', token: 'a'.repeat(32), text: 'СЕКРЕТ_СНИМОК' }],
    ['mic.state', { v: 1, type: 'mic.state', running: true, message: 'СЛУЖЕБНЫЙ_МИКРОФОН' }],
    ['pc.status', { v: 1, type: 'pc.status', id: 'p1', message: 'СЛУЖЕБНЫЙ_СТАТУС_ПК' }],
    ['telemetry', { v: 1, type: 'telemetry', cpu: 50, text: 'СЛУЖЕБНАЯ_ТЕЛЕМЕТРИЯ' }],
    ['warning', { v: 1, type: 'warning', id: 'w1', message: 'СЛУЖЕБНОЕ_ПРЕДУПРЕЖДЕНИЕ' }],
    ['error', { v: 1, type: 'error', id: 'e1', message: 'СЛУЖЕБНАЯ_ОШИБКА' }],
    ['chat.delta', { v: 1, type: 'chat.delta', id: 'd1', text: 'ТОЛЬКО_ЧАТ_БЕЗ_ОЗВУЧКИ' }],
    ['avatar.cue', { v: 1, type: 'avatar.cue', emotion: 'happy', text: 'СЛУЖЕБНЫЙ_CUE' }],
    ['avatar.state', { v: 1, type: 'avatar.state', x: 10, y: 10, text: 'СЛУЖЕБНЫЙ_STATE' }],
  ];
  for (const [, payload] of forbidden) ws.send(payload);
  await wait(240);

  const bodyText = await evaluate('document.body.innerText');
  const leaks = [];
  for (const [kind, payload] of forbidden) {
    const secret = payload.text || payload.message;
    if (secret && bodyText.includes(secret)) leaks.push(`${kind}:${secret}`);
  }
  assert.deepEqual(leaks, [], `Посторонний текст попал в UI аватара: ${JSON.stringify(leaks)}`);
  t.diagnostic(`ISOLATION_OK: проверено ${forbidden.length} посторонних/служебных типов событий — утечек 0`);
});

test('PC07 · 5) Компактный режим, «Стоп», пропуск кликов (pointer-events: none) и границы окна', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const ws = await createMockWs(t);
  const { command, evaluate, navigate, setViewport, shot } = await openEdgeStable(t, makeAvatarFixture(ws.url), SHOTS_DIR);
  await setViewport(420, 656, 1);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden && avatarController.stream.state === "ready"'), 'avatar WS ready');
  await evaluate("document.body.style.setProperty('background', '#181c24', 'important')");

  // Проверка существующей панели: сворачивание (compact) и кнопка «Стоп»
  await evaluate(`
    const h = document.getElementById('avatar-pc-hide');
    const r = h.getBoundingClientRect();
    window.__hideXY = { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    true;
  `);
  const barXY = await evaluate(`(() => {
    const r = document.getElementById('avatar-pc').getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  await command('Input.dispatchMouseEvent', { type: 'mouseMoved', ...barXY, button: 'none', clickCount: 0 });
  await wait(80);
  const hideXY = await evaluate(`(() => {
    const r = document.getElementById('avatar-pc-hide').getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  await command('Input.dispatchMouseEvent', { type: 'mouseMoved', ...hideXY, button: 'none', clickCount: 0 });
  await command('Input.dispatchMouseEvent', { type: 'mousePressed', ...hideXY, button: 'left', clickCount: 1 });
  await command('Input.dispatchMouseEvent', { type: 'mouseReleased', ...hideXY, button: 'left', clickCount: 1 });
  await until(() => evaluate('document.getElementById("avatar-pc").classList.contains("compact")'), 'compact mode');

  // Субтитр во время compact + активный режим с «Стоп»
  sendCaption(ws, SHORT_PHRASE, { epoch: 1 });
  await wait(160);
  await shot('pc07-compact-state');
  const compactProbe = await probeCaptionDOM(evaluate, SHORT_PHRASE);

  // Активируем working + listening -> проверяем доступность кнопки «Стоп» и пропуск кликов субтитром.
  await evaluate("window.__state = { mic: true, active: true };");
  ws.send({ v: 1, type: 'avatar.overlay', controls: { mic: true, active: true, level: 0.7 } });
  await until(() => evaluate('document.getElementById("avatar-pc").dataset.mode === "working" && !document.getElementById("avatar-pc").classList.contains("compact")'), 'working auto-expanded');
  const stopCheck = await evaluate(`(() => {
    const stop = document.getElementById('avatar-pc-mic');
    const r = stop.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return {
      stopRect: { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height },
      inside: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight,
      clickable: hit === stop || stop.contains(hit),
    };
  })()`);
  assert.equal(stopCheck.inside, true);
  assert.equal(stopCheck.clickable, true);
  assert.ok(compactProbe.matched.length > 0, `Субтитр отсутствует в compact-режиме: ${JSON.stringify(compactProbe.candidates)}`);
  assert.equal(compactProbe.matched[0].pointerEvents, 'none', 'Субтитр должен пропускать клики (pointer-events: none)');

  // Контекстное меню скрывает и субтитр, и панель.
  await command('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 210, y: 380, button: 'none', clickCount: 0 });
  await command('Input.dispatchMouseEvent', { type: 'mousePressed', x: 210, y: 380, button: 'right', clickCount: 1 });
  await command('Input.dispatchMouseEvent', { type: 'mouseReleased', x: 210, y: 380, button: 'right', clickCount: 1 });
  await until(() => evaluate('!document.getElementById("avatar-menu").hidden'), 'context menu open');
  assert.equal(await evaluate('getComputedStyle(document.getElementById("avatar-caption")).display'), 'none', 'Субтитр не скрыт при открытом контекстном меню');
});

test('PC07 · 6) Kujira (2.5d/2d) и 3D VRM: стоя, сидя и доступные лежачие позы при масштабах 35%, 100%, 120%', { skip: !existsSync(edge), timeout: 120000 }, async (t) => {
  const ws = await createMockWs(t);
  const { evaluate, navigate, setViewport, shot } = await openEdgeStable(t, makeAvatarFixture(ws.url), SHOTS_DIR);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady()'), 'initial avatar');
  await evaluate("document.body.style.setProperty('background', '#181c24', 'important')");

  const scales = [
    { scale: 35, w: 160, h: 266, vp: [0, 56 / 266, 1, 210 / 266] },
    { scale: 100, w: 420, h: 656, vp: [0, 56 / 656, 1, 600 / 656] },
    { scale: 120, w: 504, h: 776, vp: [0, 56 / 776, 1, 720 / 776] },
  ];
  const models = [
    { kind: '2.5d', model: 'kujira', poses: ['standing', 'sitting', 'lying'] },
    { kind: '2d', model: 'kujira', poses: ['standing', 'sitting', 'lying'] },
    ...(HAS_WHITE_VRM ? [{ kind: '3d', model: 'white-haired-girl', poses: ['standing', 'sitting', 'lying'] }] : []),
  ];

  const missingCaptions = [];
  const barIssues = [];
  const replaced = [];
  let total = 0;

  for (const s of scales) {
    await setViewport(s.w, s.h, 1);
    for (const m of models) {
      for (const reqPose of m.poses) {
        total += 1;
        const vp = reqPose === 'sitting'
          ? [0.15, 0.42, 0.7, 0.58]
          : reqPose === 'lying'
            ? [0.08, 0.52, 0.84, 0.36]
            : s.vp;
        const lift = reqPose === 'sitting' ? (m.model === 'kujira' ? 0.21 : 0.12) : 0;
        await evaluate(`avatarController.loadModel(${JSON.stringify({ kind: m.kind, model: m.model, pose: reqPose })})`);
        await evaluate(`avatarController.applyOverlayState(${JSON.stringify({ pose: reqPose, viewport: vp, seat_lift: lift })})`);
        await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), `${m.model}-${m.kind}-${reqPose}-${s.scale}`);
        sendCaption(ws, SHORT_PHRASE, { epoch: total });
        await wait(140);
        const actualPose = await evaluate('window.avatar.getPose()');
        if (actualPose !== reqPose) replaced.push(`${m.model}/${m.kind}@${s.scale}%: ${reqPose} -> ${actualPose}`);
        const probe = await probeCaptionDOM(evaluate, SHORT_PHRASE);
        const b = probe.barState.rect;
        if (!(b.l >= 0 && b.r <= s.w && b.t >= 0 && b.b <= s.h)) {
          barIssues.push(`${m.model}/${m.kind}/${actualPose}@${s.scale}% bar out of bounds: ${JSON.stringify(b)}`);
        }
        if (probe.matched.length === 0) {
          missingCaptions.push(`${m.model}/${m.kind}/${actualPose}@${s.scale}%`);
        } else {
          const c = probe.matched[0];
          if (!c.belowBar || !c.insideViewport || c.pointerEvents !== 'none') {
            barIssues.push(`${m.model}/${m.kind}/${actualPose}@${s.scale}% caption layout: ${JSON.stringify(c)}`);
          }
        }
        if (s.scale === 35 && m.model === 'kujira' && m.kind === '2.5d' && reqPose === 'standing') {
          await shot('pc07-kujira-35-standing');
        }
        if (s.scale === 120 && m.model === 'white-haired-girl' && reqPose === 'sitting') {
          await shot('pc07-vrm-120-sitting');
        }
      }
    }
  }

  t.diagnostic(`MATRIX_TOTAL=${total} HAS_WHITE_VRM=${HAS_WHITE_VRM} BAR_ISSUES=${barIssues.length} MISSING_CAPTIONS=${missingCaptions.length}`);
  t.diagnostic(`REPLACED_POSES=${JSON.stringify(replaced)}`);
  assert.deepEqual(barIssues, [], `Нарушения геометрии панели/субтитров: ${barIssues.join('; ')}`);
  assert.equal(
    missingCaptions.length,
    0,
    `Субтитр под панелью отсутствует в ${missingCaptions.length}/${total} комбинациях: ${missingCaptions.join(', ')}`,
  );
});

test('PC07 · 7) Статический аудит контракта передачи произносимой фразы (pipeline.py -> avatar)', async (t) => {
  const pipeline = await readFile(join(ROOT_DIR, 'app', 'pipeline.py'), 'utf8');
  const avatarHtml = await readFile(join(ROOT_DIR, 'ui', 'avatar', 'avatar.html'), 'utf8');
  const avatarJs = await readFile(join(ROOT_DIR, 'ui', 'avatar', 'avatar.js'), 'utf8');
  const pcBar = await readFile(join(ROOT_DIR, 'ui', 'avatar', 'pc_bar.mjs'), 'utf8');
  const pcBarCss = await readFile(join(ROOT_DIR, 'ui', 'avatar', 'pc_bar.css'), 'utf8');
  const hasOverlayCaption = /emit\(\s*["']avatar\.overlay["']\s*,\s*caption\s*=/.test(pipeline);
  const hasAvatarHtmlNode = /id=["']avatar-caption["']/.test(avatarHtml);
  const hasAvatarJsRoute = /message\.caption/.test(avatarJs) && /clearCaption/.test(avatarJs);
  const handlesCaption = /caption/.test(pcBar) && /clearCaption/.test(pcBar);
  const hasPointerEventsNone = /#avatar-caption[\s\S]*?pointer-events:\s*none/.test(pcBarCss);
  t.diagnostic(`CONTRACT pipeline=${hasOverlayCaption} avatarHtml=${hasAvatarHtmlNode} avatarJs=${hasAvatarJsRoute} pcBar=${handlesCaption} cssPointerNone=${hasPointerEventsNone}`);
  assert.ok(
    hasOverlayCaption && hasAvatarHtmlNode && hasAvatarJsRoute && handlesCaption && hasPointerEventsNone,
    `Реализация субтитров под панелью неполна: pipeline=${hasOverlayCaption}, avatar.html=${hasAvatarHtmlNode}, avatar.js=${hasAvatarJsRoute}, pc_bar.mjs=${handlesCaption}, pc_bar.css=${hasPointerEventsNone}`,
  );
});
