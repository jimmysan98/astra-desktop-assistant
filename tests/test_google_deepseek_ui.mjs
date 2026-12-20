import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { edge, openEdge, until } from './dashboard_edge.mjs';

const rootDir = fileURLToPath(new URL('../', import.meta.url));
const shotsDir = process.env.ASTRA_DEEPSEEK_SHOTS || '';
// Валидный 1x1 JPEG (base64) только для изолированного превью #pc-picture.
const TINY_JPEG_B64 = '/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA=';

async function openEdgeStable(t, installFixture, dir) {
  try {
    return await openEdge(t, installFixture, dir);
  } catch (err) {
    if (/Timed out waiting for Edge DevTools/.test(err?.message || '')) {
      return await openEdge(t, installFixture, dir);
    }
    throw err;
  }
}

async function saveShot(page, name) {
  if (!shotsDir) return;
  await mkdir(shotsDir, { recursive: true });
  await page.shot(name);
}

async function sendKey(page, key, code = key, keyCode = 0, text = '') {
  const payload = { key, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode };
  await page.command('Input.dispatchKeyEvent', {
    type: text ? 'keyDown' : 'rawKeyDown',
    ...payload,
    ...(text ? { text, unmodifiedText: text } : {}),
  });
  await page.command('Input.dispatchKeyEvent', { type: 'keyUp', ...payload });
  await wait(40);
}

async function clickMouse(page, selector, clickCount = 1) {
  const box = await page.evaluate(`(() => {
    const r = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  await page.command('Input.dispatchMouseEvent', { type: 'mousePressed', button: 'left', x: box.x, y: box.y, clickCount });
  await page.command('Input.dispatchMouseEvent', { type: 'mouseReleased', button: 'left', x: box.x, y: box.y, clickCount });
  await wait(35);
}

function makeFixture(initialOpts = {}) {
  const opts = {
    provider: 'deepseek',
    model: 'deepseek-flash',
    offline: false,
    pcPreviewJpeg: '',
    failPcPreview: false,
    rejectPcPreview: false,
    delayPcPreview: false,
    pcResolveResult: true,
    ...initialOpts,
  };

  window.__xss = null;
  const state = (window.__ds = {
    opts,
    sockets: [],
    wsSent: [],
    newConvCalls: [],
    pcResolveCalls: [],
    pcPreviewCalls: [],
    pcStopCalls: 0,
    jarvisCalls: [],
    pendingPreview: null,
    screenCloudEnabled: false,
    profile: {
      name: 'Владелец',
      wake_name: 'Астра',
      wake_only: false,
      city: 'Москва',
      persona: '',
      provider: opts.provider,
      model: opts.model,
      volume: 80,
      microphone: '',
      memory: true,
      web: false,
      auto_city: false,
      offline: opts.offline,
      native: false,
      keys: { deepseek: { saved: true, enabled: true } },
      mcp_url: '',
      mcp_tools: '',
      folder: '',
    },
    emitProfile(overrides = {}) {
      Object.assign(state.profile, overrides);
      window.dispatchEvent(new CustomEvent('astra-profile', { detail: { ...state.profile } }));
    },
    lastWs() {
      return state.sockets[state.sockets.length - 1];
    },
    receive(event) {
      state.lastWs()?.receive(event);
    },
    disconnectWs() {
      state.lastWs()?.close();
    },
  });

  window.WebSocket = class MockWebSocket extends EventTarget {
    static OPEN = 1;
    constructor(url) {
      super();
      this.url = url;
      this.readyState = 0;
      state.sockets.push(this);
      setTimeout(() => {
        if (this.readyState !== 0) return;
        this.readyState = 1;
        this.dispatchEvent(new Event('open'));
      }, 20);
    }
    send(raw) {
      const msg = JSON.parse(raw);
      state.wsSent.push(msg);
      if (msg.type === 'auth') {
        setTimeout(() => {
          if (this.readyState === 1) this.receive({ type: 'ready' });
        }, 15);
      }
    }
    receive(event) {
      if (this.readyState !== 1) return;
      this.dispatchEvent(new MessageEvent('message', { data: JSON.stringify({ v: 1, ...event }) }));
    }
    close() {
      if (this.readyState === 3) return;
      this.readyState = 3;
      this.dispatchEvent(new Event('close'));
    }
  };

  window.pywebview = {
    api: {
      get_ws_config: async () => ({ url: 'ws://127.0.0.1:24567/v1', token: 'mock-ds-ws-token' }),
      get_settings: async () => ({ theme: 'obsidian', mode: 'chat', voice: 'xenia' }),
      get_offline_stt_state: async () => ({ running: false, available: false, error: '' }),
      get_click_through: async () => false,
      get_commands: async () => [],
      get_avatar: async () => ({ kind: '2.5d', model: 'kujira', custom: false }),
      get_avatar_library: async () => [],
      get_profile: async () => ({ ...state.profile }),
      get_microphones: async () => [],
      get_audio_input_state: async () => ({
        devices: [], default: '', selected: '', active: '', running: false, available: false, native: false, error: '',
      }),
      get_voice_access: async () => ({
        offline: state.profile.offline,
        fish: { saved: false, enabled: false },
        elevenlabs: { saved: false, enabled: false },
      }),
      new_conversation: async (history, chatId) => {
        state.newConvCalls.push({ history, chatId });
        return true;
      },
      delete_conversation: async () => true,
      prepare_chat_file: async (name, encoded) => ({
        token: 'tok_ds_file_1',
        name,
        text: new TextDecoder().decode(Uint8Array.from(atob(encoded), c => c.charCodeAt(0))),
        note: '',
      }),
      screen_cloud_status: async () => ({
        enabled: state.screenCloudEnabled && !state.profile.offline,
        offline: state.profile.offline,
      }),
      set_screen_cloud: async (enabled) => {
        state.screenCloudEnabled = enabled === true && !state.profile.offline && state.profile.provider !== 'none';
        return state.screenCloudEnabled;
      },
      resolve_pc_review: async (token, index) => {
        state.pcResolveCalls.push({ token, index });
        return state.opts.pcResolveResult;
      },
      pc_preview: async (token) => {
        state.pcPreviewCalls.push(token);
        if (state.opts.delayPcPreview) {
          return await new Promise((resolve, reject) => {
            state.pendingPreview = { resolve, reject };
          });
        }
        if (state.opts.rejectPcPreview) throw new Error('preview boom');
        if (state.opts.failPcPreview) return null;
        if (state.opts.pcPreviewJpeg === 'SYNTH') {
          const c = document.createElement('canvas');
          c.width = 360;
          c.height = 180;
          const ctx = c.getContext('2d');
          ctx.fillStyle = '#1f2330';
          ctx.fillRect(0, 0, 360, 180);
          ctx.strokeStyle = '#3b4259';
          ctx.strokeRect(10, 10, 340, 160);
          ctx.fillStyle = '#2d3448';
          ctx.fillRect(190, 44, 110, 38);
          ctx.fillStyle = '#e5e7eb';
          ctx.font = '14px sans-serif';
          ctx.fillText('Печать', 220, 68);
          ctx.fillStyle = '#9ca3af';
          ctx.font = '11px sans-serif';
          ctx.fillText('СИНТЕТИЧЕСКИЙ МАКЕТ ОКНА (НЕ ЭКРАН)', 22, 152);
          const b64 = c.toDataURL('image/jpeg', 0.85).split(',')[1];
          state.lastSynthJpeg = b64;
          return b64;
        }
        return state.opts.pcPreviewJpeg;
      },
      stop_pc_control: async () => {
        state.pcStopCalls += 1;
        return true;
      },
      execute_jarvis_action: async (cmd, payload) => {
        state.jarvisCalls.push({ cmd, payload });
        return { success: true, result: { message: 'mock' } };
      },
    },
  };
}

function installWith(opts) {
  return new Function(`(${makeFixture.toString()})(${JSON.stringify(opts || {})})`);
}

async function checkDialogLayout(page, label) {
  return await page.evaluate(`(() => {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const dlg = document.getElementById('pc-review');
    const dr = dlg.getBoundingClientRect();
    const clipped = [];
    for (const sel of ['#pc-window', '#pc-deny', '#pc-allow']) {
      const el = document.querySelector(sel);
      if (!el || el.hidden) continue;
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0 || r.left < -1 || r.top < -1 || r.right > vw + 1 || r.bottom > vh + 1) {
        clipped.push({ sel, r: { l: Math.round(r.left), t: Math.round(r.top), r: Math.round(r.right), b: Math.round(r.bottom) }, vw, vh });
      }
    }
    return {
      label: ${JSON.stringify(label)}, vw, vh,
      rootOverflowX: document.documentElement.scrollWidth - vw,
      dlgFits: dr.left >= -1 && dr.top >= -1 && dr.right <= vw + 1 && dr.bottom <= vh + 1,
      clipped,
    };
  })()`);
}

test('Путь «Плюс → Управление ПК» и голосовой chat.user «Астра, на компьютере найди кнопку Печать»', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({ provider: 'deepseek', model: 'deepseek-flash' }), shotsDir);
  await page.setViewport(1366, 768, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.getElementById("btn-send-chat").disabled'), 'ws ready');

  // 1) Плюс -> Tab до #chat-control-pc -> Enter -> префикс «ПК, » и подсказка #pc-hint.
  await page.evaluate('document.getElementById("composer-tools-toggle").focus()');
  await sendKey(page, 'Enter', 'Enter', 13, '\r');
  await until(() => page.evaluate('!document.getElementById("composer-tools").hidden'), 'tools open');
  assert.equal(await page.evaluate('document.activeElement.id'), 'attach-files');
  await sendKey(page, 'Tab', 'Tab', 9);
  await sendKey(page, 'Tab', 'Tab', 9);
  assert.equal(await page.evaluate('document.activeElement.id'), 'chat-control-pc');
  await sendKey(page, 'Enter', 'Enter', 13, '\r');
  assert.equal(await page.evaluate('document.getElementById("composer-tools").hidden'), true);
  assert.equal(await page.evaluate('document.getElementById("chat-input-text").value'), 'ПК, ');
  assert.equal(await page.evaluate('document.getElementById("pc-hint").hidden'), false);
  await saveShot(page, 'deepseek-plus-to-pc-1366x768');

  // 2) Блокировка запуска управления ПК вместе с вложениями.
  await page.evaluate(`{
    const dt = new DataTransfer();
    dt.items.add(new File(['SECRET_FILE'], 'note.txt'));
    document.querySelector('.conversation-main').dispatchEvent(new DragEvent('drop', { dataTransfer: dt }));
  }`);
  await until(() => page.evaluate('document.querySelectorAll("#chat-files .file-card").length === 1'), 'file attached');
  await page.evaluate(`{
    const i = document.getElementById('chat-input-text');
    i.value = 'ПК, напечатай SECRET_ARG_123';
    i.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('document.getElementById("toast-container").textContent.includes("отдельно от вложений")'), 'blocked with file');
  assert.equal(await page.evaluate('window.__ds.wsSent.filter(m => m.type === "chat.send").length'), 0);
  await page.click('#chat-files button + button');
  await wait(40);

  // 3) Голосовое событие chat.user «Астра, на компьютере найди кнопку Печать».
  await page.evaluate(`window.__ds.receive({
    type: 'chat.user',
    id: 'voice-ds-print',
    text: 'Астра, на компьютере найди кнопку Печать',
  })`);
  await until(() => page.evaluate('document.querySelectorAll(".chat-msg-user").length === 1'), 'voice user bubble');
  assert.equal(await page.evaluate('document.querySelector(".chat-msg-user .chat-turn-state").textContent'), 'Голосовой ввод');
  assert.equal(await page.evaluate('document.getElementById("current-chat-title").textContent'), 'Управление ПК');

  // Проверяем, что pc.start('voice-ds-print') сработал: pc.review с этим id принимается.
  const tok = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
  await page.evaluate(`window.__ds.receive({
    type: 'pc.review', id: 'voice-ds-print', token: '${tok}',
    windows: ['chrome.exe — Отчёт'],
    preview: false,
    cloud: 'Сервис deepseek (deepseek-flash) получит запрос, снимки выбранного окна и выполненные шаги только для этой задачи.',
    description: 'Астра, на компьютере найди кнопку Печать',
  })`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'review accepted for voice id');
  await page.click('#pc-deny');
  await until(() => page.evaluate('window.__ds.pcResolveCalls.length === 1'), 'voice review denied');

  // Проверяем отсутствие текста команды и токена в localStorage, sessionStorage и заголовке чата.
  const storage = await page.evaluate(`({
    title: document.getElementById('current-chat-title').textContent,
    ls: JSON.stringify(Object.fromEntries(Object.entries(localStorage))),
    ss: JSON.stringify(Object.fromEntries(Object.entries(sessionStorage))),
  })`);
  assert.equal(storage.title, 'Управление ПК');
  for (const forbidden of ['кнопку Печать', 'на компьютере', tok, 'SECRET_ARG_123']) {
    assert.equal(storage.ls.includes(forbidden), false, `В localStorage не должно быть: ${forbidden}`);
    assert.equal(storage.ss.includes(forbidden), false, `В sessionStorage не должно быть: ${forbidden}`);
  }
  assert.deepEqual(await page.evaluate('window.__ds.jarvisCalls'), []);
  assert.equal(await page.evaluate('window.__ds.profile.model'), 'deepseek-flash');
});

test('Разграничение согласия на данные и подтверждения действия: deepseek-flash (снимок) vs deepseek-chat (текст и координаты)', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({
    provider: 'deepseek',
    model: 'deepseek-flash',
    pcPreviewJpeg: 'SYNTH',
    delayPcPreview: true,
  }), shotsDir);
  await page.setViewport(1366, 768, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.getElementById("btn-send-chat").disabled'), 'ws ready');

  // Запускаем задачу для deepseek-flash.
  await page.evaluate(`{
    const i = document.getElementById('chat-input-text');
    i.value = 'ПК, найди кнопку Печать';
    i.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__ds.wsSent.some(m => m.type === "chat.send")'), 'flash turn sent');
  const flashTurn = await page.evaluate('window.__ds.wsSent.find(m => m.type === "chat.send").id');

  // Этап 1 (Flash): согласие на передачу кадра выбранного окна.
  const t1 = '10000000000000000000000000000001';
  await page.evaluate(`window.__ds.receive({
    type: 'pc.review', id: ${JSON.stringify(flashTurn)}, token: '${t1}',
    windows: ['chrome.exe — Страница печати'],
    preview: false,
    cloud: 'Сервис deepseek (deepseek-flash) получит запрос, снимки выбранного окна и выполненные шаги только для этой задачи. До 5 действий, каждое — после подтверждения.',
    description: 'найди кнопку Печать',
  })`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'flash consent open');
  assert.equal(await page.evaluate('document.getElementById("pc-title").textContent'), 'Разрешить анализ окна?');
  assert.equal(await page.evaluate('document.getElementById("pc-cloud").hidden'), false);
  assert.match(await page.evaluate('document.getElementById("pc-cloud").textContent'), /deepseek-flash/);
  assert.match(await page.evaluate('document.getElementById("pc-cloud").textContent'), /снимки выбранного окна/);
  assert.equal(await page.evaluate('document.getElementById("pc-allow").textContent'), 'Разрешить для задачи');
  assert.equal(await page.evaluate('document.getElementById("pc-picture").hidden'), true);
  assert.equal(await page.evaluate('window.__ds.pcPreviewCalls.length'), 0);
  await saveShot(page, 'deepseek-flash-consent-1366x768');
  await page.setViewport(819, 512, 1.25);
  await saveShot(page, 'deepseek-flash-consent-819x512');
  await wait(340);
  await clickMouse(page, '#pc-allow');
  await until(() => page.evaluate('window.__ds.pcResolveCalls.length === 1'), 'flash consent allowed');

  // Этап 2 (Flash): отдельное подтверждение конкретного действия с превью и меткой координат.
  const t2 = '10000000000000000000000000000002';
  await page.evaluate(`window.__ds.receive({
    type: 'pc.review', id: ${JSON.stringify(flashTurn)}, token: '${t2}',
    windows: ['chrome.exe — Страница печати'],
    preview: true, point: [0.65, 0.35],
    cloud: '',
    description: 'Щёлкнуть (650, 350)',
  })`);
  await until(() => page.evaluate('window.__ds.pendingPreview !== null'), 'flash preview pending');
  assert.equal(await page.evaluate('document.getElementById("pc-title").textContent'), 'Проверить действие ИИ');
  assert.equal(await page.evaluate('document.getElementById("pc-cloud").hidden'), true);
  assert.equal(await page.evaluate('document.getElementById("pc-allow").textContent'), 'Выполнить один раз');
  assert.equal(await page.evaluate('document.getElementById("pc-allow").disabled'), true);
  await page.evaluate(`{
    const c = document.createElement('canvas');
    c.width = 360; c.height = 180;
    const ctx = c.getContext('2d');
    ctx.fillStyle = '#1f2330'; ctx.fillRect(0, 0, 360, 180);
    ctx.strokeStyle = '#3b4259'; ctx.strokeRect(10, 10, 340, 160);
    ctx.fillStyle = '#2d3448'; ctx.fillRect(190, 44, 110, 38);
    ctx.fillStyle = '#e5e7eb'; ctx.font = '14px sans-serif'; ctx.fillText('Печать', 218, 68);
    ctx.fillStyle = '#9ca3af'; ctx.font = '11px sans-serif'; ctx.fillText('СИНТЕТИЧЕСКИЙ МАКЕТ ОКНА (НЕ ЭКРАН)', 22, 152);
    window.__ds.pendingPreview.resolve(c.toDataURL('image/jpeg', 0.85).split(',')[1]);
    window.__ds.pendingPreview = null;
  }`);
  await until(() => page.evaluate('!document.getElementById("pc-picture").hidden'), 'flash preview ready');
  assert.deepEqual(
    await page.evaluate('(() => { const s = document.querySelector("#pc-picture span"); return { hidden: s.hidden, l: s.style.left, t: s.style.top }; })()'),
    { hidden: false, l: '65%', t: '35%' },
  );
  // На 819x512 синтетический кадр 360x180 может требовать прокрутки .pc-body перед активацией #pc-allow.
  await page.evaluate(`{
    const b = document.querySelector('#pc-review .pc-body');
    b.scrollTop = b.scrollHeight;
    b.dispatchEvent(new Event('scroll'));
  }`);
  await until(() => page.evaluate('!document.getElementById("pc-allow").disabled'), 'flash allow enabled after scroll');
  await saveShot(page, 'deepseek-flash-action-819x512');
  await page.click('#pc-deny');
  await until(() => page.evaluate('window.__ds.pcResolveCalls.length === 2'), 'flash action denied');

  // --- Текстовая модель deepseek-chat: только текст и координаты, без снимка ---
  await page.evaluate(`{
    window.__ds.opts.delayPcPreview = false;
    window.__ds.emitProfile({ provider: 'deepseek', model: 'deepseek-chat', offline: false });
    const dt = new DataTransfer();
    dt.items.add(new File(['abc'], 'a.txt'));
    document.querySelector('.conversation-main').dispatchEvent(new DragEvent('drop', { dataTransfer: dt }));
  }`);
  await until(() => page.evaluate('document.getElementById("file-info").textContent.includes("только текст файлов и фото")'), 'deepseek attachment hint');
  await page.click('#chat-files button + button');
  await wait(40);

  await page.evaluate(`{
    const i = document.getElementById('chat-input-text');
    i.value = 'ПК, нажми кнопку Печать';
    i.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__ds.wsSent.filter(m => m.type === "chat.send").length === 2'), 'text turn sent');
  const textTurn = await page.evaluate('window.__ds.wsSent.filter(m => m.type === "chat.send")[1].id');
  const t3 = '20000000000000000000000000000001';
  const prevCallsBefore = await page.evaluate('window.__ds.pcPreviewCalls.length');
  await page.evaluate(`window.__ds.receive({
    type: 'pc.review', id: ${JSON.stringify(textTurn)}, token: '${t3}',
    windows: ['notepad.exe — Печать'],
    preview: false,
    cloud: 'Сервис deepseek (deepseek-chat) получит запрос, распознанный текст окна с координатами и выполненные шаги только для этой задачи. До 5 действий, каждое — после подтверждения.',
    description: 'нажми кнопку Печать',
  })`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'text consent open');
  assert.match(await page.evaluate('document.getElementById("pc-cloud").textContent'), /deepseek-chat/);
  assert.match(await page.evaluate('document.getElementById("pc-cloud").textContent'), /распознанный текст окна с координатами/);
  assert.equal(await page.evaluate('document.getElementById("pc-picture").hidden'), true);
  assert.equal(await page.evaluate('window.__ds.pcPreviewCalls.length'), prevCallsBefore, 'На этапе согласия текстовый режим не запрашивает превью');
  await saveShot(page, 'deepseek-text-consent-819x512');
  await page.click('#pc-deny');
});

test('Дубли заголовков, длинные команды, прокрутка до конца, XSS/bidi и вёрстка 819×512 и 1366×768', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({ provider: 'deepseek', model: 'deepseek-chat' }), shotsDir);
  await page.setViewport(819, 512, 1.25);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.getElementById("btn-send-chat").disabled'), 'ws ready');

  await page.evaluate(`{
    const i = document.getElementById('chat-input-text');
    i.value = 'ПК, введи длинный текст';
    i.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__ds.wsSent.some(m => m.type === "chat.send")'), 'turn sent');
  const turnId = await page.evaluate('window.__ds.wsSent.find(m => m.type === "chat.send").id');

  const longDesc = 'Напечатать «<img src=x onerror="window.__xss=77">\u202E\n' + 'Длинная строка команды 1234567890 '.repeat(35) + 'КОНЕЦ»';
  await page.evaluate(`window.__ds.receive({
    type: 'pc.review', id: ${JSON.stringify(turnId)}, token: '30000000000000000000000000000001',
    windows: ['notepad.exe — Документ', 'notepad.exe — Документ'],
    preview: false,
    description: ${JSON.stringify(longDesc)},
  })`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'long review open');

  const opts = await page.evaluate('[...document.getElementById("pc-window").options].map(o => o.textContent)');
  assert.deepEqual(opts, ['Выберите окно…', '№1 · notepad.exe — Документ', '№2 · notepad.exe — Документ']);
  assert.equal(await page.evaluate('window.__xss'), null);
  assert.equal(await page.evaluate('document.querySelectorAll("#pc-description img").length'), 0);
  assert.match(await page.evaluate('document.getElementById("pc-description").textContent'), /\[U\+202E\]/);
  assert.equal(await page.evaluate('document.getElementById("pc-allow").disabled'), true);
  assert.match(await page.evaluate('document.getElementById("pc-rule").textContent'), /Прокрутите до конца/);

  // Выбираем окно №2 (элемент доступен через прокрутку .pc-body).
  await page.evaluate(`{
    const s = document.getElementById('pc-window');
    s.scrollIntoView({ block: 'center' });
    s.value = '1';
    s.dispatchEvent(new Event('change'));
    const b = document.querySelector('#pc-review .pc-body');
    b.scrollTop = 0;
    b.dispatchEvent(new Event('scroll'));
  }`);
  await wait(40);
  // Окно и кнопки остаются видимыми при любой прокрутке длинного описания.
  assert.equal(await page.evaluate('document.getElementById("pc-allow").disabled'), true);
  const lay819 = await checkDialogLayout(page, '819x512');
  assert.equal(lay819.dlgFits, true, `Диалог не помещается в 819x512: ${JSON.stringify(lay819)}`);
  assert.deepEqual(lay819.clipped, [], 'Выбор окна и кнопки должны помещаться на 819×512');
  await saveShot(page, 'deepseek-dup-titles-long-819x512');

  // Прокручиваем до конца -> кнопка включается, #pc-window тоже видим.
  await page.evaluate(`{
    const b = document.querySelector('#pc-review .pc-body');
    b.scrollTop = b.scrollHeight;
    b.dispatchEvent(new Event('scroll'));
  }`);
  await until(() => page.evaluate('!document.getElementById("pc-allow").disabled'), 'allow enabled after scroll');
  const lay819Bottom = await checkDialogLayout(page, '819x512-bottom');
  assert.deepEqual(lay819Bottom.clipped, []);

  // Проверка на 1366×768.
  await page.setViewport(1366, 768, 1);
  await wait(80);
  const lay1366 = await checkDialogLayout(page, '1366x768');
  assert.equal(lay1366.dlgFits, true);
  assert.deepEqual(lay1366.clipped, []);
  await saveShot(page, 'deepseek-dup-titles-long-1366x768');
  await page.click('#pc-deny');
});

test('Клавиатура в #pc-review и блокировка небезопасного подтверждения (isTrusted, двойной/быстрый клик, превью, Esc, отказ, обрыв WS, смена чата, просроченный токен)', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({
    provider: 'deepseek',
    model: 'deepseek-flash',
    pcPreviewJpeg: TINY_JPEG_B64,
  }), shotsDir);
  await page.setViewport(1024, 640, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.getElementById("btn-send-chat").disabled'), 'ws ready');

  const startPc = async (n) => {
    await page.evaluate(`{
      const i = document.getElementById('chat-input-text');
      i.value = 'ПК, клик 100 100';
      i.dispatchEvent(new Event('input', { bubbles: true }));
    }`);
    await page.click('#btn-send-chat');
    await until(() => page.evaluate(`window.__ds.wsSent.filter(m => m.type === "chat.send").length === ${n}`), `turn ${n}`);
    return await page.evaluate(`window.__ds.wsSent.filter(m => m.type === "chat.send")[${n - 1}].id`);
  };

  // 1) Клавиатура + синтетический клик + быстрый/двойной клик.
  const id1 = await startPc(1);
  const tok1 = '40000000000000000000000000000001';
  await page.evaluate(`window.__ds.receive({
    type: 'pc.review', id: ${JSON.stringify(id1)}, token: '${tok1}',
    windows: ['calc.exe — Калькулятор'], preview: false, description: 'Щёлкнуть (100, 100)',
  })`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'open 1');
  assert.equal(await page.evaluate('document.activeElement.id'), 'pc-deny');

  // Синтетический клик (isTrusted === false).
  await page.evaluate('document.getElementById("pc-allow").dispatchEvent(new MouseEvent("click", { bubbles: true }))');
  assert.equal(await page.evaluate('window.__ds.pcResolveCalls.length'), 0);

  // Мгновенный клик (< 300 мс после открытия) отклоняется!
  await clickMouse(page, '#pc-allow', 1);
  assert.equal(await page.evaluate('window.__ds.pcResolveCalls.length'), 0);
  assert.match(await page.evaluate('document.getElementById("pc-rule").textContent'), /нажмите ещё раз/);

  // Повторный/двойной клик (detail === 2) отклоняется!
  await wait(340);
  await clickMouse(page, '#pc-allow', 2);
  assert.equal(await page.evaluate('window.__ds.pcResolveCalls.length'), 0);

  // Tab переходит к #pc-allow, Shift+Tab назад к #pc-deny (видимая обводка :focus-visible), Enter отклоняет.
  await page.evaluate('document.getElementById("pc-deny").focus()');
  await sendKey(page, 'Tab', 'Tab', 9);
  assert.equal(await page.evaluate('document.activeElement.id'), 'pc-allow');
  assert.notEqual(await page.evaluate('getComputedStyle(document.getElementById("pc-allow")).outlineStyle'), 'none');
  await page.command('Input.dispatchKeyEvent', { type: 'rawKeyDown', key: 'Tab', code: 'Tab', windowsVirtualKeyCode: 9, modifiers: 8 });
  await page.command('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Tab', code: 'Tab', windowsVirtualKeyCode: 9, modifiers: 8 });
  await wait(30);
  assert.equal(await page.evaluate('document.activeElement.id'), 'pc-deny');
  assert.notEqual(await page.evaluate('getComputedStyle(document.getElementById("pc-deny")).outlineStyle'), 'none');
  await sendKey(page, 'Enter', 'Enter', 13, '\r');
  await until(() => page.evaluate('window.__ds.pcResolveCalls.length === 1'), 'deny via Enter');
  assert.deepEqual(await page.evaluate('window.__ds.pcResolveCalls[0]'), { token: tok1, index: null });

  // 2) Esc при active && !pending -> stop_pc_control() + turn.cancel, поздний review игнорируется.
  await sendKey(page, 'Escape', 'Escape', 27);
  await until(() => page.evaluate('window.__ds.pcStopCalls >= 1 && window.__ds.wsSent.some(m => m.type === "turn.cancel")'), 'Esc stops pc');
  await page.evaluate(`window.__ds.receive({
    type: 'pc.review', id: ${JSON.stringify(id1)}, token: '40000000000000000000000000000002',
    windows: ['calc.exe — Калькулятор'], preview: false, description: 'Поздний',
  })`);
  await wait(60);
  assert.equal(await page.evaluate('document.getElementById("pc-review").open'), false);

  // 3) Недоступное превью (null и reject): кнопка остаётся выключенной.
  const id2 = await startPc(2);
  await page.evaluate(`{
    window.__ds.opts.failPcPreview = true;
    window.__ds.receive({
      type: 'pc.review', id: ${JSON.stringify(id2)}, token: '40000000000000000000000000000003',
      windows: ['calc.exe — Калькулятор'], preview: true, description: 'Клик',
    });
  }`);
  await until(() => page.evaluate('document.getElementById("pc-note").textContent.includes("Снимок недоступен")'), 'preview null error');
  assert.equal(await page.evaluate('document.getElementById("pc-allow").disabled'), true);
  await sendKey(page, 'Escape', 'Escape', 27);
  await wait(50);

  await page.evaluate(`{
    window.__ds.opts.failPcPreview = false;
    window.__ds.opts.rejectPcPreview = true;
    window.__ds.receive({
      type: 'pc.review', id: ${JSON.stringify(id2)}, token: '40000000000000000000000000000004',
      windows: ['calc.exe — Калькулятор'], preview: true, description: 'Клик',
    });
  }`);
  await until(() => page.evaluate('document.getElementById("pc-note").textContent.includes("Снимок недоступен")'), 'preview reject error');
  assert.equal(await page.evaluate('document.getElementById("pc-allow").disabled'), true);
  await saveShot(page, 'deepseek-preview-unavailable-1024x640');
  await page.click('#pc-deny');
  await wait(40);

  // 4) Просроченный токен (resolve_pc_review -> false).
  await page.evaluate(`{
    window.__ds.opts.pcResolveResult = false;
    window.__ds.receive({
      type: 'pc.review', id: ${JSON.stringify(id2)}, token: '40000000000000000000000000000005',
      windows: ['calc.exe — Калькулятор'], preview: false, description: 'Просроченный',
    });
  }`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'expired open');
  await wait(340);
  await clickMouse(page, '#pc-allow', 1);
  await until(() => page.evaluate('document.getElementById("toast-container").textContent.includes("Подтверждение недоступно")'), 'expired toast');
  assert.equal(await page.evaluate('document.getElementById("pc-review").open'), false);
  await page.evaluate('window.__ds.opts.pcResolveResult = true');

  // 5) Смена чата при открытом #pc-review закрывает его и вызывает stop_pc_control().
  const stopBeforeSwitch = await page.evaluate('window.__ds.pcStopCalls');
  await page.evaluate(`window.__ds.receive({
    type: 'pc.review', id: ${JSON.stringify(id2)}, token: '40000000000000000000000000000006',
    windows: ['calc.exe — Перед сменой'], preview: false, description: 'Смена чата',
  })`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'open before switch');
  await page.evaluate('document.getElementById("btn-new-chat").click()');
  await until(() => page.evaluate(`!document.getElementById("pc-review").open && window.__ds.pcStopCalls > ${stopBeforeSwitch}`), 'switch stopped pc');

  // 6) Обрыв WS при открытом #pc-review закрывает его и вызывает stop_pc_control().
  const id3 = await startPc(3);
  const stopBeforeDrop = await page.evaluate('window.__ds.pcStopCalls');
  await page.evaluate(`window.__ds.receive({
    type: 'pc.review', id: ${JSON.stringify(id3)}, token: '40000000000000000000000000000007',
    windows: ['calc.exe — Перед обрывом'], preview: false, description: 'Обрыв WS',
  })`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'open before drop');
  await page.evaluate('window.__ds.disconnectWs()');
  await until(() => page.evaluate(`!document.getElementById("pc-review").open && window.__ds.pcStopCalls > ${stopBeforeDrop}`), 'drop stopped pc');
});

test('Регрессия DS-1 (контракт deepseek-flash): app/pc_control.py обязан использовать pc_uses_ocr(provider, model) для текста согласия и text_only', async () => {
  const pcControlSrc = await readFile(join(rootDir, 'app/pc_control.py'), 'utf8');
  assert.match(pcControlSrc, /if pc_uses_ocr\(provider, model\) else "снимки выбранного окна"/);
  assert.match(pcControlSrc, /text_only\s*=\s*pc_uses_ocr\(provider, model\)/);
  assert.doesNotMatch(pcControlSrc, /text_only\s*=\s*provider\s*==\s*["']deepseek["']/);
});

test('Регрессия DS-2. Точка вне границ кадра блокирует подтверждение', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({
    provider: 'deepseek',
    model: 'deepseek-flash',
    pcPreviewJpeg: 'SYNTH',
  }), shotsDir);
  await page.setViewport(1024, 640, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.getElementById("btn-send-chat").disabled'), 'ws ready');

  await page.evaluate(`{
    const i = document.getElementById('chat-input-text');
    i.value = 'ПК, клик 10 10';
    i.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__ds.wsSent.some(m => m.type === "chat.send")'), 'turn sent');
  const turnId = await page.evaluate('window.__ds.wsSent.find(m => m.type === "chat.send").id');

  await page.evaluate(`window.__ds.receive({
    type: 'pc.review', id: ${JSON.stringify(turnId)}, token: '50000000000000000000000000000001',
    windows: ['calc.exe — Калькулятор'], preview: true, point: [2.5, -0.4],
    description: 'Щёлкнуть (вне границ)',
  })`);
  await until(() => page.evaluate('!document.getElementById("pc-picture").hidden'), 'preview shown');
  await saveShot(page, 'deepseek-ds2-marker-blocked-1024x640');
  assert.equal(await page.evaluate('document.getElementById("pc-allow").disabled'), true);
  const marker = await page.evaluate('(() => { const s = document.querySelector("#pc-picture span"); return { hidden: s.hidden, left: s.style.left, top: s.style.top }; })()');
  assert.equal(
    marker.hidden,
    true,
    `Маркер отрисован за пределами кадра: ${JSON.stringify(marker)}`,
  );
});

test('Регрессия DS-3 (поздний ответ): chat.delta с неизвестным id не должен создавать сообщение в активном чате', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({ provider: 'deepseek', model: 'deepseek-chat' }), shotsDir);
  await page.setViewport(1024, 640, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.getElementById("btn-send-chat").disabled'), 'ws ready');

  await page.evaluate(`window.__ds.receive({
    type: 'chat.delta', id: 'ghost-deepseek-delta', text: 'Чужой поздний фрагмент',
  })`);
  await wait(60);
  const count = await page.evaluate('document.querySelectorAll(".chat-msg-astra").length');
  assert.equal(count, 0, 'chat.delta с неизвестным id не должен попадать в текущий чат (ui/dashboard/dashboard.js:918-920)');
});

test('WebView2 (pywebview): живая проверка DeepSeek PC UI, масштабирования Windows 125%, фокуса и глобального Esc', {
  todo: 'Не выполнялось: стенд запускает изолированный headless Edge, не WebView2/pywebview и не Windows-окна',
}, () => {
  assert.fail('Требуется интеграционная приёмка Astra в WebView2');
});
