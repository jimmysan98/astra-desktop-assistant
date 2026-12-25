import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { edge, openEdge, startBrowser, until } from './dashboard_edge.mjs';
import { isPCRequest, messageCommandText } from '../ui/dashboard/pc_control.mjs';
import { mkdtemp } from 'node:fs/promises';
import { tmpdir } from 'node:os';

const rootDir = fileURLToPath(new URL('../', import.meta.url));
const shotsDir = process.env.ASTRA_HELIUM_SHOTS || '';
const dashboardHtml = await readFile(join(rootDir, 'ui/dashboard/dashboard.html'), 'utf8');

// Реальный PC UI проверяется по наличию #pc-review / #pc-window / #pc-cloud в dashboard.html.
const hasRealPcUi = /id=["']pc-review["']/i.test(dashboardHtml) &&
  /id=["']pc-window["']/i.test(dashboardHtml) &&
  /id=["']pc-cloud["']/i.test(dashboardHtml);
// Валидный 1x1 JPEG (base64) для проверки загрузки и decode() реального #pc-picture.
const TINY_JPEG_B64 = '/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA=';

async function saveShot(page, name) {
  if (!shotsDir) return;
  await mkdir(shotsDir, { recursive: true });
  await page.shot(name);
}

async function openEdgeStable(t, installFixture, dir) {
  try {
    return await openEdge(t, installFixture, dir);
  } catch (err) {
    // На холодном старте msedge с новым USERPROFILE первый DevTools-таймаут иногда превышает 12 с.
    if (/Timed out waiting for Edge DevTools/.test(err?.message || '')) {
      return await openEdge(t, installFixture, dir);
    }
    throw err;
  }
}

async function settleAnimations(page) {
  await page.evaluate('Promise.all(document.getAnimations({ subtree: true }).map(a => a.finished.catch(() => {})))');
  await wait(320);
}

function makeDashboardFixture(initialOpts = {}) {
  const opts = {
    offline: false,
    provider: 'deepseek',
    model: 'deepseek-chat',
    screenCloudEnabled: false,
    failScreenCloudStatus: false,
    rejectSetScreenCloud: false,
    jarvisAvailable: false,
    delayNewConversation: false,
    delaySendChatFiles: false,
    delayScreenPreview: false,
    autoOpenWs: true,
    autoAuthReady: true,
    dispatchProfile: true,
    ...initialOpts,
  };

  window.__xss = undefined;
  const state = (window.__pcTest = {
    opts,
    sockets: [],
    wsSent: [],
    apiCalls: [],
    newConversationCalls: [],
    searchOnceCalls: [],
    openSourceCalls: [],
    jarvisCalls: [],
    pcResolveCalls: [],
    taskGrants: [],
    pcPreviewCalls: [],
    pcStopCalls: 0,
    unexpectedPcCalls: [],
    pendingResolvers: {
      newConversation: null,
      sendChatFiles: null,
      screenPreview: null,
      pcPreview: null,
    },
    screenCloudEnabled: opts.screenCloudEnabled,
    offline: opts.offline,
    provider: opts.provider,
    model: opts.model,
    profile: {
      name: 'Тест',
      wake_name: 'Астра',
      wake_only: false,
      city: 'Москва',
      persona: '',
      provider: opts.provider,
      model: opts.model,
      volume: 80,
      microphone: opts.inputs?.selected || '',
      memory: true,
      web: false,
      auto_city: false,
      offline: opts.offline,
      native: Boolean(opts.inputs?.native),
      keys: { deepseek: { saved: true, enabled: true } },
      mcp_url: '',
      mcp_tools: '',
      folder: '',
    },
    emitProfile(overrides = {}) {
      Object.assign(state.profile, overrides);
      if ('offline' in overrides) state.offline = overrides.offline;
      if ('provider' in overrides) state.provider = overrides.provider;
      if ('model' in overrides) state.model = overrides.model;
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
    static CONNECTING = 0;
    static CLOSING = 2;
    static CLOSED = 3;
    constructor(url) {
      super();
      this.url = url;
      this.readyState = 0;
      this.sent = [];
      state.sockets.push(this);
      if (opts.autoOpenWs) {
        setTimeout(() => this.open(), 20);
      }
    }
    open() {
      if (this.readyState !== 0) return;
      this.readyState = 1;
      this.dispatchEvent(new Event('open'));
    }
    send(raw) {
      const msg = JSON.parse(raw);
      this.sent.push(msg);
      state.wsSent.push(msg);
      if (msg.type === 'auth' && opts.autoAuthReady) {
        setTimeout(() => {
          if (this.readyState === 1) this.receive({ type: 'ready' });
        }, 15);
      }
    }
    receive(event) {
      if (this.readyState !== 1) return;
      this.dispatchEvent(
        new MessageEvent('message', { data: JSON.stringify({ v: 1, ...event }) }),
      );
    }
    fail() {
      this.dispatchEvent(new Event('error'));
    }
    close() {
      if (this.readyState === 3) return;
      this.readyState = 3;
      this.dispatchEvent(new Event('close'));
    }
  };

  const api = {
    get_ws_config: async () => ({ url: 'ws://127.0.0.1:19876/v1', token: 'mock-ws-token-isolated' }),
    get_settings: async () => ({ theme: 'obsidian', mode: 'chat', voice: 'xenia' }),
    get_offline_stt_state: async () => ({ running: false, available: false, error: '' }),
    get_click_through: async () => false,
    get_commands: async () => [],
    get_avatar: async () => ({ kind: '2.5d', model: 'kujira', custom: false }),
    get_avatar_library: async () => [],
    get_profile: async () => {
      if (!opts.dispatchProfile) throw new Error('Deferred profile in test');
      return { ...state.profile };
    },
    get_microphones: async () => [],
    get_audio_input_state: async () => opts.inputs || ({
      devices: [], default: '', selected: '', active: '', running: false, available: false, native: false, error: '',
    }),
    get_voice_access: async () => ({
      offline: state.offline,
      fish: { saved: false, enabled: false },
      elevenlabs: { saved: false, enabled: false },
    }),
    new_conversation: async (history, chatId) => {
      state.newConversationCalls.push({ history, chatId });
      state.apiCalls.push(['new_conversation', chatId]);
      if (state.opts.delayNewConversation) {
        return await new Promise((resolve) => {
          state.pendingResolvers.newConversation = resolve;
        });
      }
      return true;
    },
    delete_conversation: async (chatId) => {
      state.apiCalls.push(['delete_conversation', chatId]);
      return true;
    },
    prepare_chat_file: async (name, encoded) => {
      state.apiCalls.push(['prepare_chat_file', name]);
      if (name === 'fail.txt') return { error: 'Не удалось прочитать файл (тест).' };
      const bytes = Uint8Array.from(atob(encoded), (c) => c.charCodeAt(0));
      const text = new TextDecoder().decode(bytes);
      return { token: 'tok_file_888', name, text, note: '' };
    },
    capture_chat_screen: async () => {
      state.apiCalls.push(['capture_chat_screen']);
      if (state.opts.failCapture) return { error: 'Не удалось снять экран (тест).' };
      return {
        token: 'tok_screen_999',
        name: 'Снимок <img src=x onerror="window.__xss=21">.jpg',
        text: 'SECRET_OCR_999 <script>window.__xss=22</script>',
        image: 'U0VDUkVUX0JBU0U2NF9GUkFNRV85OTk=',
        note: '',
      };
    },
    screen_preview: async (token) => {
      state.apiCalls.push(['screen_preview', token]);
      if (state.opts.delayScreenPreview) {
        return await new Promise((resolve) => {
          state.pendingResolvers.screenPreview = resolve;
        });
      }
      return {
        token,
        name: 'Автоснимок.jpg',
        text: 'PRIVATE_LOCAL_OCR_777',
        image: 'UFJJVkFURV9GUkFNRV83Nzc=',
        note: '',
      };
    },
    send_chat_files: async (id, text, mode, tokens, chatId) => {
      state.apiCalls.push(['send_chat_files', id, tokens, chatId]);
      if (state.opts.delaySendChatFiles) {
        return await new Promise((resolve) => {
          state.pendingResolvers.sendChatFiles = resolve;
        });
      }
      return { queued: true };
    },
    screen_cloud_status: async () => {
      state.apiCalls.push(['screen_cloud_status']);
      if (state.opts.failScreenCloudStatus) throw new Error('status unavailable');
      return { enabled: state.screenCloudEnabled && !state.offline, offline: state.offline };
    },
    set_screen_cloud: async (enabled) => {
      state.apiCalls.push(['set_screen_cloud', enabled]);
      if (state.opts.rejectSetScreenCloud) throw new Error('set failed');
      const allowed = enabled === true && !state.offline && state.provider !== 'none';
      state.screenCloudEnabled = allowed;
      return allowed;
    },
    open_search_once: async (token) => {
      state.searchOnceCalls.push(token);
      return true;
    },
    open_source: async (url) => {
      state.openSourceCalls.push(url);
      return { ok: true };
    },
    resolve_pc_review: async (token, index, independent) => {
      state.pcResolveCalls.push({ token, index, independent });
      return state.opts.pcResolveResult ?? true;
    },
    start_pc_task: async (token, indices, independent) => {
      state.taskGrants.push({ token, indices, independent });
      return true;
    },
    pc_preview: async (token) => {
      state.pcPreviewCalls.push(token);
      if (state.opts.delayPcPreview) {
        return await new Promise((resolve) => {
          state.pendingResolvers.pcPreview = resolve;
        });
      }
      if (state.opts.failPcPreview) return null;
      return state.opts.pcPreviewJpeg ?? '';
    },
    stop_pc_control: async () => {
      state.pcStopCalls += 1;
      return true;
    },
  };

  if (opts.inputs) {
    api.save_profile = async profile => {
      state.apiCalls.push(['save_profile', profile.microphone]);
      Object.assign(state.profile, profile);
      return { ok: true };
    };
    api.toggle_offline_stt = async on => {
      state.apiCalls.push(['toggle_offline_stt', on]);
      return true;
    };
  }

  if (opts.jarvisAvailable) {
    api.execute_jarvis_action = async (cmd, payload) => {
      state.jarvisCalls.push({ cmd, payload });
      return { success: true, result: { message: `Заглушка: ${cmd}` } };
    };
  }

  window.pywebview = {
    api: new Proxy(api, {
      get(target, prop, receiver) {
        if (typeof prop === 'string' && prop.startsWith('pc_')) {
          state.unexpectedPcCalls.push(prop);
        }
        return Reflect.get(target, prop, receiver);
      },
    }),
  };
}

function installWith(opts) {
  // openEdge сериализует только тело функции без замыканий, поэтому подставляем опции явно.
  return new Function(`(${makeDashboardFixture.toString()})(${JSON.stringify(opts || {})})`);
}

async function sendKey(page, key, code = key, keyCode = 0, text = '') {
  const payload = {
    key,
    code,
    windowsVirtualKeyCode: keyCode,
    nativeVirtualKeyCode: keyCode,
  };
  await page.command('Input.dispatchKeyEvent', {
    type: text ? 'keyDown' : 'rawKeyDown',
    ...payload,
    ...(text ? { text, unmodifiedText: text } : {}),
  });
  await page.command('Input.dispatchKeyEvent', { type: 'keyUp', ...payload });
  await wait(40);
}

async function checkLayout(page, label, selectorsToCheck) {
  const report = await page.evaluate(`(() => {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const rootOverflowX = document.documentElement.scrollWidth - vw;
    const clipped = [];
    const hiddenZero = [];
    for (const sel of ${JSON.stringify(selectorsToCheck)}) {
      const elements = document.querySelectorAll(sel);
      for (const el of elements) {
        const style = getComputedStyle(el);
        if (el.hidden || style.display === 'none' || style.visibility === 'hidden') continue;
        if (typeof el.checkVisibility === 'function' && !el.checkVisibility({ checkOpacity: false, checkVisibilityCSS: true })) continue;
        const rect = el.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) {
          hiddenZero.push({ sel, id: el.id, text: (el.textContent || '').trim().slice(0, 40) });
          continue;
        }
        if (rect.left < -1 || rect.top < -1 || rect.right > vw + 1 || rect.bottom > vh + 1) {
          clipped.push({
            sel, id: el.id, text: (el.textContent || '').trim().slice(0, 40),
            rect: { l: Math.round(rect.left), t: Math.round(rect.top), r: Math.round(rect.right), b: Math.round(rect.bottom) },
            viewport: { vw, vh },
            reason: 'viewport',
          });
          continue;
        }
        let parent = el.parentElement;
        while (parent && parent !== document.body) {
          const ps = getComputedStyle(parent);
          const ox = ps.overflowX;
          const oy = ps.overflowY;
          if (['hidden', 'clip'].includes(ox) || ['hidden', 'clip'].includes(oy)) {
            const pr = parent.getBoundingClientRect();
            if (
              (['hidden', 'clip'].includes(ox) && (rect.left < pr.left - 1.5 || rect.right > pr.right + 1.5)) ||
              (['hidden', 'clip'].includes(oy) && (rect.top < pr.top - 1.5 || rect.bottom > pr.bottom + 1.5))
            ) {
              clipped.push({
                sel, id: el.id, text: (el.textContent || '').trim().slice(0, 40),
                rect: { l: Math.round(rect.left), t: Math.round(rect.top), r: Math.round(rect.right), b: Math.round(rect.bottom) },
                parent: parent.id || parent.className,
                parentRect: { l: Math.round(pr.left), t: Math.round(pr.top), r: Math.round(pr.right), b: Math.round(pr.bottom) },
                reason: 'clipped-by-parent',
              });
              break;
            }
          }
          parent = parent.parentElement;
        }
      }
    }
    const composerBtns = [...document.querySelectorAll('#chat-form button')].filter((el) => {
      const s = getComputedStyle(el);
      return !el.hidden && s.display !== 'none' && s.visibility !== 'hidden';
    });
    const overlaps = [];
    for (let i = 0; i < composerBtns.length; i++) {
      const a = composerBtns[i].getBoundingClientRect();
      for (let j = i + 1; j < composerBtns.length; j++) {
        const b = composerBtns[j].getBoundingClientRect();
        const ix = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const iy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (ix > 1 && iy > 1) {
          overlaps.push([composerBtns[i].id, composerBtns[j].id, Math.round(ix), Math.round(iy)]);
        }
      }
    }
    return { vw, vh, dpr: window.devicePixelRatio, rootOverflowX, clipped, hiddenZero, overlaps };
  })()`);
  return { label, ...report };
}

test('Реальный Dashboard (Edge, подмена pywebview/WS): меню «Плюс», «ПК, …» и согласие #screen-cloud', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({ offline: false, provider: 'deepseek', dispatchProfile: false }), shotsDir);
  await page.setViewport(1366, 768, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');

  // До прихода astra-profile чекбокс согласия уже заблокирован (исправлен дефект D8).
  const preProfileConsent = await page.evaluate(`(() => {
    const el = document.getElementById('screen-cloud');
    return { checked: el.checked, disabled: el.disabled, label: el.closest('label').textContent.trim() };
  })()`);
  assert.equal(preProfileConsent.checked, false);
  assert.equal(preProfileConsent.disabled, true, 'До astra-profile #screen-cloud должен быть выключен');

  // 1) Офлайн-профиль блокирует согласие.
  await page.evaluate('window.__pcTest.emitProfile({ offline: true, provider: "deepseek" })');
  await until(() => page.evaluate('document.getElementById("screen-cloud").disabled === true'), 'offline disables consent');
  assert.equal(await page.evaluate('document.getElementById("screen-cloud").checked'), false);

  // 2) provider: "none" при online — чекбокс выключен (disabled === true).
  await page.evaluate('window.__pcTest.emitProfile({ offline: false, provider: "none" })');
  await wait(80);
  await page.evaluate('document.getElementById("composer-tools-toggle").click()');
  await until(() => page.evaluate('!document.getElementById("composer-tools").hidden'), 'tools open');
  assert.equal(await page.evaluate('document.getElementById("screen-cloud").disabled'), true);
  assert.equal(await page.evaluate('document.getElementById("screen-cloud").checked'), false);

  // 3) Ошибка screen_cloud_status сбрасывает галочку и оставляет чекбокс заблокированным.
  await page.evaluate(`
    window.__pcTest.opts.failScreenCloudStatus = true;
    window.__pcTest.emitProfile({ offline: false, provider: 'deepseek' });
  `);
  await wait(80);
  assert.equal(await page.evaluate('document.getElementById("screen-cloud").checked'), false);
  assert.equal(await page.evaluate('document.getElementById("screen-cloud").disabled'), true, 'При ошибке статуса #screen-cloud должен оставаться заблокированным');

  // 4) Нормальное включение согласия для deepseek.
  await page.evaluate(`
    window.__pcTest.opts.failScreenCloudStatus = false;
    window.__pcTest.emitProfile({ offline: false, provider: 'deepseek' });
  `);
  await wait(80);
  await page.click('#screen-cloud');
  await until(() => page.evaluate('document.getElementById("screen-cloud").checked === true'), 'consent checked');
  await saveShot(page, 'dashboard-plus-menu-1366x768');

  // Проверяем ясность формулировки согласия (она не называет модель/окно/команды ПК).
  const consentText = preProfileConsent.label;
  assert.match(consentText, /Отправлять снимки/);
  const consentMentionsModelOrWindow = /deepseek|gemini|окно|пк,/i.test(consentText);
  assert.equal(consentMentionsModelOrWindow, false, 'Пробел UX: формулировка #screen-cloud не указывает модель, окно и ПК-команды');

  // 5) Вход через «Плюс» -> «Управление ПК» и «Команды ПК».
  assert.equal(await page.evaluate('document.getElementById("composer-tools-toggle").getAttribute("aria-expanded")'), 'true');
  assert.equal(await page.evaluate('Boolean(document.getElementById("chat-control-pc"))'), true);
  await page.click('#chat-control-pc');
  assert.equal(await page.evaluate('document.getElementById("composer-tools").hidden'), true);
  assert.equal(await page.evaluate('document.getElementById("chat-input-text").value'), 'ПК, ');
  assert.equal(await page.evaluate('document.getElementById("pc-hint").hidden'), false);
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = '';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#composer-tools-toggle');
  await page.click('#chat-pc-help');
  assert.equal(await page.evaluate('document.getElementById("composer-tools").hidden'), true);
  assert.equal(await page.evaluate('document.getElementById("chat-input-text").value'), 'Покажи команды ПК');
  assert.equal(await page.evaluate('document.activeElement.id'), 'chat-input-text');

  // Отправка по Enter.
  await sendKey(page, 'Enter', 'Enter', 13, '\r');
  await until(() => page.evaluate('window.__pcTest.wsSent.some(m => m.type === "chat.send")'), 'help chat.send');
  const firstSend = await page.evaluate('window.__pcTest.wsSent.find(m => m.type === "chat.send")');
  assert.equal(firstSend.text, 'Покажи команды ПК');
  assert.equal(firstSend.mode, 'chat');
  await page.evaluate(`window.__pcTest.receive({ type: 'chat.done', id: ${JSON.stringify(firstSend.id)}, text: 'Справка отправлена' })`);
  await until(() => page.evaluate('document.getElementById("btn-stop-chat").hidden'), 'help done');

  // 6) Явная команда «ПК, нажми Enter» передаётся без изменений и не запускает pywebview напрямую.
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'ПК, нажми Enter';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send").length === 2'), 'pc chat.send');
  const pcSend = await page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send")[1]');
  assert.equal(pcSend.text, 'ПК, нажми Enter');
  assert.deepEqual(await page.evaluate('window.__pcTest.jarvisCalls'), []);
  assert.deepEqual(await page.evaluate('window.__pcTest.pcResolveCalls'), []);
  assert.deepEqual(await page.evaluate('window.__pcTest.unexpectedPcCalls'), []);

  // 7) Кнопка «Управление ПК» с прикреплённым файлом отказывает и просит убрать вложения.
  await page.evaluate(`{
    const dt = new DataTransfer();
    dt.items.add(new File(['abc'], 'a.txt'));
    document.querySelector('.conversation-main').dispatchEvent(new DragEvent('drop', { dataTransfer: dt }));
  }`);
  await until(() => page.evaluate('document.querySelectorAll("#chat-files .file-card").length === 1'), 'file before pc');
  await page.click('#composer-tools-toggle');
  await page.click('#chat-control-pc');
  await until(() => page.evaluate('document.getElementById("toast-container").textContent.includes("Уберите вложения")'), 'pc blocked with attachments');
});

test('Реальный Dashboard (Edge, подмена pywebview/WS): кнопка остановки, Esc и закрытие диалогов', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({ failCapture: true }), shotsDir);
  await page.setViewport(1366, 768, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');

  // Esc теперь висит на document — закрывает #composer-tools даже при фокусе вне #tab-home (исправлен D1b).
  await page.click('#composer-tools-toggle');
  await until(() => page.evaluate('!document.getElementById("composer-tools").hidden'), 'tools open');
  await page.evaluate('document.activeElement?.blur?.()');
  await sendKey(page, 'Escape', 'Escape', 27);
  assert.equal(await page.evaluate('document.getElementById("composer-tools").hidden'), true, 'Esc должен закрывать #composer-tools даже при фокусе вне #tab-home');

  // При фокусе внутри #tab-home Esc закрывает открытое меню «Плюс» и возвращает фокус.
  await page.evaluate('document.getElementById("composer-tools-toggle").focus()');
  await page.click('#composer-tools-toggle');
  await until(() => page.evaluate('!document.getElementById("composer-tools").hidden'), 'tools reopened');
  await sendKey(page, 'Escape', 'Escape', 27);
  assert.equal(await page.evaluate('document.getElementById("composer-tools").hidden'), true);
  assert.equal(await page.evaluate('document.activeElement.id'), 'composer-tools-toggle');

  // Отказ/ошибка снимка экрана не добавляет вложение и показывает сообщение.
  await page.click('#composer-tools-toggle');
  await page.click('#attach-screen');
  await until(() => page.evaluate('document.getElementById("toast-container").textContent.includes("Не удалось снять экран")'), 'capture error toast');
  assert.equal(await page.evaluate('document.querySelectorAll("#chat-files .file-card").length'), 0);

  // Запускаем обычный (не PC) активный ход и проверяем Esc (для PC см. отдельный тест ниже).
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'Обычный вопрос без префикса';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.some(m => m.type === "chat.send")'), 'turn started');
  const turnId = await page.evaluate('window.__pcTest.wsSent.find(m => m.type === "chat.send").id');
  await page.evaluate(`window.__pcTest.receive({ type: 'chat.delta', id: ${JSON.stringify(turnId)}, text: 'Выполняю…' })`);
  await until(() => page.evaluate('!document.getElementById("btn-stop-chat").hidden'), 'stop visible');

  await page.evaluate('document.getElementById("chat-input-text").focus()');
  await sendKey(page, 'Escape', 'Escape', 27);
  const cancelsAfterEsc = await page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "turn.cancel").length');
  assert.equal(cancelsAfterEsc, 0, 'Обычный чат-ход не отменяется по Esc (для PC-хода Esc вызывает #btn-stop-chat)');

  // Кнопка «Остановить» отправляет turn.cancel и блокируется до завершения хода.
  await page.click('#btn-stop-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.some(m => m.type === "turn.cancel")'), 'turn.cancel sent');
  const cancelMsg = await page.evaluate('window.__pcTest.wsSent.find(m => m.type === "turn.cancel")');
  assert.equal(cancelMsg.id, turnId);
  assert.equal(await page.evaluate('document.getElementById("btn-stop-chat").disabled'), true);
  assert.equal(await page.content('#agent-connection-state'), 'Остановка ответа…');

  await page.evaluate(`window.__pcTest.receive({ type: 'chat.done', id: ${JSON.stringify(turnId)}, text: 'Выполняю…', cancelled: true })`);
  await until(() => page.evaluate('document.getElementById("btn-stop-chat").hidden'), 'stop hidden after cancel');
  assert.match(await page.evaluate('document.querySelector(".chat-msg-astra .chat-turn-state").textContent'), /Ответ остановлен/);

  // Esc закрывает диалог #file-preview и очищает содержимое.
  await page.evaluate(`
    const dt = new DataTransfer();
    dt.items.add(new File(['<p>preview</p>'], 'doc.txt'));
    document.querySelector('.conversation-main').dispatchEvent(new DragEvent('drop', { dataTransfer: dt }));
  `);
  await until(() => page.evaluate('document.querySelectorAll("#chat-files .file-card").length === 1'), 'file attached');
  await page.click('#chat-files button');
  await until(() => page.evaluate('document.getElementById("file-preview").open'), 'preview open');
  await sendKey(page, 'Escape', 'Escape', 27);
  await until(() => page.evaluate('!document.getElementById("file-preview").open'), 'preview closed');
  await until(() => page.evaluate('document.querySelector("#file-preview pre").textContent === ""'), 'preview text cleared');
  assert.equal(await page.evaluate('document.querySelector("#file-preview pre").textContent'), '');
  assert.equal(await page.evaluate('document.querySelector("#file-preview img").getAttribute("src")'), null);
});

test('Реальный Dashboard (Edge, подмена pywebview/WS): смена чата, потеря связи WS, поздний ответ и вложения', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({ delayNewConversation: false }), shotsDir);
  await page.setViewport(1366, 768, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');

  // --- Сценарий 1: смена чата при активном ходе ---
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'Первый чат: вопрос';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.some(m => m.type === "chat.send")'), 'turn A sent');
  const turnA = await page.evaluate('window.__pcTest.wsSent.find(m => m.type === "chat.send").id');
  await page.evaluate(`window.__pcTest.receive({ type: 'chat.delta', id: ${JSON.stringify(turnA)}, text: 'Начало ответа A' })`);
  await until(() => page.evaluate('!document.getElementById("btn-stop-chat").hidden'), 'stop A visible');

  // Задерживаем new_conversation, чтобы увидеть промежуточное состояние при смене чата.
  await page.evaluate('window.__pcTest.opts.delayNewConversation = true');
  await page.click('#btn-new-chat');
  await until(() => page.evaluate('window.__pcTest.pendingResolvers.newConversation !== null'), 'switch pending');
  assert.equal(await page.evaluate('document.getElementById("btn-stop-chat").hidden'), true, 'Факт D2: при смене чата Stop скрывается без turn.cancel по WS');
  assert.equal(await page.evaluate('document.getElementById("btn-send-chat").disabled'), true);
  assert.equal(await page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "turn.cancel").length'), 0);
  await page.evaluate('window.__pcTest.pendingResolvers.newConversation(true); window.__pcTest.pendingResolvers.newConversation = null;');
  await until(() => page.evaluate('!document.getElementById("btn-send-chat").disabled'), 'switch completed');

  // Поздний ответ чата A (с search_offer) не должен появиться в пустом чате B.
  await page.evaluate(`
    window.__pcTest.receive({ type: 'chat.delta', id: ${JSON.stringify(turnA)}, text: ' · поздний хвост A' });
    window.__pcTest.receive({
      type: 'chat.done',
      id: ${JSON.stringify(turnA)},
      text: 'Начало ответа A · поздний хвост A',
      search_offer: { token: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', query: 'запрос-чата-A' },
    });
  `);
  await wait(80);
  assert.equal(await page.evaluate('document.querySelectorAll(".chat-msg").length'), 0);
  assert.equal(await page.evaluate('document.querySelector(".search-once")'), null);

  // Но в localStorage история чата A сохранена (и без токена search_offer).
  const storageAfterA = await page.evaluate('localStorage.getItem("astra_chat_history_v1")');
  assert.match(storageAfterA, /Начало ответа A · поздний хвост A/);
  assert.doesNotMatch(storageAfterA, /aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/);

  // --- Сценарий 2: потеря связи WS и переподключение ---
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'Второй чат: связь';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send").length === 2'), 'turn B sent');
  const turnB = await page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send")[1].id');
  await page.evaluate(`window.__pcTest.receive({ type: 'chat.delta', id: ${JSON.stringify(turnB)}, text: 'Часть B' })`);
  await until(() => page.evaluate('!document.getElementById("btn-stop-chat").hidden'), 'stop B visible');

  await page.evaluate('window.__pcTest.disconnectWs()');
  await until(() => page.evaluate('document.getElementById("btn-send-chat").disabled === true'), 'disconnected disables send');
  assert.equal(await page.evaluate('document.getElementById("btn-stop-chat").hidden'), true, 'Факт D3: при обрыве WS Stop скрыт');
  assert.match(await page.content('#chat-feedback'), /Связь прервана/);
  assert.match(await page.evaluate('document.querySelector(".chat-msg-astra .chat-turn-state").textContent'), /Связь прервана/);

  // Ждём автоматического переподключения.
  await until(() => page.evaluate('window.__pcTest.sockets.length >= 2 && !document.getElementById("btn-send-chat").disabled'), 'ws reconnected');

  // Поздний ответ с тем же id (turnB) игнорируется благодаря finishedTurns.
  await page.evaluate(`
    window.__pcTest.receive({ type: 'chat.delta', id: ${JSON.stringify(turnB)}, text: ' ЗАПРЕЩЁННЫЙ ХВОСТ' });
    window.__pcTest.receive({ type: 'chat.done', id: ${JSON.stringify(turnB)}, text: 'ЗАПРЕЩЁННЫЙ ИТОГ' });
  `);
  await wait(80);
  const bubbleB = await page.evaluate('document.querySelector(".chat-msg-astra .chat-bubble-text").textContent');
  assert.doesNotMatch(bubbleB, /ЗАПРЕЩЁННЫЙ/);

  // Поздний chat.done с неизвестным id теперь игнорируется (исправлен D4!).
  await page.evaluate(`
    window.__pcTest.receive({ type: 'chat.done', id: 'ghost-old-session-turn', text: 'Ответ из старой сессии' });
  `);
  await wait(80);
  const textsAfterGhostDone = await page.evaluate('[...document.querySelectorAll(".chat-msg-astra .chat-bubble-text")].map(e => e.textContent)');
  assert.equal(textsAfterGhostDone.includes('Ответ из старой сессии'), false, 'chat.done с неизвестным id должен игнорироваться');

  // D4b. Поздние фрагменты ответа не должны создавать новый ход.
  await page.evaluate(`
    window.__pcTest.receive({ type: 'chat.delta', id: 'ghost-delta-turn', text: 'Хвост delta из старой сессии' });
  `);
  await wait(80);
  const textsAfterGhostDelta = await page.evaluate('[...document.querySelectorAll(".chat-msg-astra .chat-bubble-text")].map(e => e.textContent)');
  assert.equal(textsAfterGhostDelta.includes('Хвост delta из старой сессии'), false, 'chat.delta с неизвестным id должен игнорироваться');

  // --- Сценарий 3: валидный одноразовый search_offer ---
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'Тест поиска';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send").length === 3'), 'turn C sent');
  const turnC = await page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send")[2].id');
  await page.evaluate(`window.__pcTest.receive({
    type: 'chat.done', id: ${JSON.stringify(turnC)}, text: 'Пусто',
    search_offer: { token: '0123456789abcdef0123456789abcdef', query: 'погода' },
  })`);
  await until(() => page.evaluate('Boolean(document.querySelector(".search-once"))'), 'search_offer shown');
  await page.click('.search-once');
  await until(() => page.evaluate('window.__pcTest.searchOnceCalls.length === 1'), 'search_offer invoked');
  assert.equal(await page.evaluate('window.__pcTest.searchOnceCalls[0]'), '0123456789abcdef0123456789abcdef');
  assert.equal(await page.evaluate('document.querySelector(".search-once")'), null);
  assert.doesNotMatch(await page.evaluate('localStorage.getItem("astra_chat_history_v1")'), /0123456789abcdef0123456789abcdef/);
});

test('Реальный Dashboard (Edge, подмена pywebview/WS): отложенный send_chat_files и поздний chat.screen при смене чата', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({ delaySendChatFiles: true, delayScreenPreview: true }), shotsDir);
  await page.setViewport(1366, 768, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');

  // Запускаем отправку файла и меняем чат, пока send_chat_files висит.
  await page.evaluate(`
    const dt = new DataTransfer();
    dt.items.add(new File(['file-in-flight'], 'flight.txt'));
    document.querySelector('.conversation-main').dispatchEvent(new DragEvent('drop', { dataTransfer: dt }));
  `);
  await until(() => page.evaluate('document.querySelectorAll("#chat-files .file-card").length === 1'), 'flight file');
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.pendingResolvers.sendChatFiles !== null'), 'send pending');
  const sendId = await page.evaluate('window.__pcTest.apiCalls.find(c => c[0] === "send_chat_files")[1]');

  await page.click('#btn-new-chat');
  await wait(80);
  await page.evaluate('window.__pcTest.pendingResolvers.sendChatFiles({ queued: false, error: "fail" }); window.__pcTest.pendingResolvers.sendChatFiles = null;');
  await wait(80);
  assert.equal(await page.evaluate('document.querySelectorAll(".chat-msg").length'), 0);
  assert.equal(await page.evaluate('document.querySelectorAll("#chat-files .file-card").length'), 0);

  // Поздний chat.screen после удаления чата не отрисовывает снимок в новом чате.
  await page.evaluate(`
    window.__pcTest.receive({ type: 'chat.user', id: 'voice-late', text: 'Что на экране?' });
    window.__pcTest.receive({ type: 'chat.screen', id: 'voice-late', token: 'late-tok' });
  `);
  await until(() => page.evaluate('window.__pcTest.pendingResolvers.screenPreview !== null'), 'screen preview pending');
  await page.click('#btn-clear-chat');
  await wait(80);
  await page.evaluate('window.__pcTest.pendingResolvers.screenPreview({ token: "late-tok", name: "Утечка.jpg", text: "LEAK", image: "AAAA" }); window.__pcTest.pendingResolvers.screenPreview = null;');
  await wait(80);
  assert.equal(await page.evaluate('document.querySelectorAll(".chat-bubble .file-card").length'), 0);
  assert.ok(sendId);
});

test('Реальный Dashboard (Edge, подмена pywebview/WS): XSS-экранирование, ссылки и невидимые bidi-символы', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith(), shotsDir);
  await page.setViewport(1366, 768, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');

  const xssTitle = 'Окно <img src=x onerror="window.__xss=1"> <script>window.__xss=2</script> \u202Etxt.exe';
  const xssReply = '<b>Жирный</b><svg onload="window.__xss=3"></svg><img src=x onerror="window.__xss=4">';
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = ${JSON.stringify(xssTitle)};
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.some(m => m.type === "chat.send")'), 'xss sent');
  const turnId = await page.evaluate('window.__pcTest.wsSent.find(m => m.type === "chat.send").id');

  await page.evaluate(`
    window.__pcTest.receive({
      type: 'chat.sources', id: ${JSON.stringify(turnId)},
      items: [
        { url: 'javascript:alert(1)', title: 'Bad JS' },
        { url: 'data:text/html,<script>window.__xss=5</script>', title: 'Bad Data' },
        { url: 'https://user:pass@example.com/secret', title: 'Bad Auth' },
        { url: 'https://example.com/ok', title: '<img src=x onerror="window.__xss=6">OK', snippet: '<svg onload="window.__xss=7">' },
      ],
    });
    window.__pcTest.receive({
      type: 'chat.done', id: ${JSON.stringify(turnId)}, text: ${JSON.stringify(xssReply)},
      search_offer: { token: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', query: '<svg onload="window.__xss=8">q' },
    });
    window.__pcTest.receive({ type: 'warning', id: 'w1', message: '<img src=x onerror="window.__xss=9">warn' });
  `);

  // Также проверяем XSS через имя и содержимое вложения + #file-preview.
  await page.evaluate(`
    const dt = new DataTransfer();
    dt.items.add(new File(['<img src=x onerror="window.__xss=10"><b>body</b>'], '<b>evil</b>.txt'));
    document.querySelector('.conversation-main').dispatchEvent(new DragEvent('drop', { dataTransfer: dt }));
  `);
  await until(() => page.evaluate('document.querySelectorAll("#chat-files .file-card").length === 1'), 'xss file');
  await page.click('#chat-files button');
  await until(() => page.evaluate('document.getElementById("file-preview").open'), 'xss preview');

  const xssCheck = await page.evaluate(`({
    xssFlag: window.__xss ?? null,
    dangerousEls: document.querySelectorAll('.chat-bubble-text img, .chat-bubble-text script, .chat-bubble-text svg, .chat-bubble-text b, #current-chat-title img, #chat-thread-list img, #file-preview pre b, #file-preview pre img, .source-link img, #chat-feedback img').length,
    userText: document.querySelector('.chat-msg-user .chat-bubble-text').textContent,
    replyText: document.querySelector('.chat-msg-astra .chat-bubble-text').textContent,
    previewText: document.querySelector('#file-preview pre').textContent,
    sourceCount: document.querySelectorAll('.source-link:not(.search-once)').length,
    sourceTitle: document.querySelector('.source-link:not(.search-once) span:last-child')?.textContent || '',
    searchOfferText: document.querySelector('.search-once span:last-child')?.textContent || '',
    feedbackText: document.getElementById('chat-feedback').textContent,
  })`);

  assert.equal(xssCheck.xssFlag, null);
  assert.equal(xssCheck.dangerousEls, 0);
  assert.equal(xssCheck.userText, xssTitle);
  assert.equal(xssCheck.replyText, xssReply);
  assert.equal(xssCheck.previewText, '<img src=x onerror="window.__xss=10"><b>body</b>');
  assert.equal(xssCheck.sourceCount, 1);
  assert.equal(xssCheck.sourceTitle, '<img src=x onerror="window.__xss=6">OK');
  assert.equal(xssCheck.searchOfferText, 'Открыть в Google · <svg onload="window.__xss=8">q');
  assert.equal(xssCheck.feedbackText, '<img src=x onerror="window.__xss=9">warn');

  // Проверка видимости bidi-символов: текущий Dashboard не заменяет \u202E на [U+202E].
  assert.equal(xssCheck.userText.includes('\u202E'), true, 'Факт D6: невидимые bidi-символы не раскрываются в тексте чата');
  await sendKey(page, 'Escape', 'Escape', 27);
});

test('Реальный Dashboard (Edge, подмена pywebview/WS): нет утечек кадров/токенов/OCR в localStorage и payload; фиксация риска ввода пароля в чат', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith(), shotsDir);
  await page.setViewport(1366, 768, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');

  // 1) Файл + снимок экрана через «Плюс».
  await page.evaluate(`
    const dt = new DataTransfer();
    dt.items.add(new File(['SECRET_FILE_BODY_888'], 'secret.txt'));
    document.querySelector('.conversation-main').dispatchEvent(new DragEvent('drop', { dataTransfer: dt }));
  `);
  await until(() => page.evaluate('document.querySelectorAll("#chat-files .file-card").length === 1'), 'secret file');
  await page.click('#composer-tools-toggle');
  await page.click('#attach-screen');
  await until(() => page.evaluate('document.querySelectorAll("#chat-files .file-card").length === 2'), 'secret screen');
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.apiCalls.some(c => c[0] === "send_chat_files")'), 'files sent');
  const fileTurnId = await page.evaluate('window.__pcTest.apiCalls.find(c => c[0] === "send_chat_files")[1]');
  await page.evaluate(`window.__pcTest.receive({ type: 'chat.done', id: ${JSON.stringify(fileTurnId)}, text: 'Готово', memory_scope: 'user' })`);

  // 2) Автоматический снимок с local_preview только на chat.delta (не на chat.done).
  await page.evaluate(`
    window.__pcTest.receive({ type: 'chat.user', id: 'voice-ocr', text: 'Что на экране?' });
    window.__pcTest.receive({ type: 'chat.screen', id: 'voice-ocr', token: 'tok_auto_777' });
    window.__pcTest.receive({ type: 'chat.delta', id: 'voice-ocr', text: 'PRIVATE_LOCAL_OCR_777', local_preview: true });
    window.__pcTest.receive({ type: 'chat.done', id: 'voice-ocr', text: 'PRIVATE_LOCAL_OCR_777', memory_scope: 'user' });
  `);
  await until(() => page.evaluate('document.querySelectorAll(".chat-bubble .file-card").length === 3'), 'auto screen rendered');

  const dump = await page.evaluate(`({
    ls: Object.fromEntries(Object.entries(localStorage)),
    ss: Object.fromEntries(Object.entries(sessionStorage)),
  })`);
  const lsText = JSON.stringify(dump.ls);
  const ssText = JSON.stringify(dump.ss);
  for (const secret of [
    'SECRET_FILE_BODY_888',
    'tok_file_888',
    'SECRET_OCR_999',
    'tok_screen_999',
    'U0VDUkVUX0JBU0U2NF9GUkFNRV85OTk=',
    'PRIVATE_LOCAL_OCR_777',
    'tok_auto_777',
    'UFJJVkFURV9GUkFNRV83Nzc=',
  ]) {
    assert.equal(lsText.includes(secret), false, `Секрет не должен попасть в localStorage: ${secret}`);
    assert.equal(ssText.includes(secret), false, `Секрет не должен попасть в sessionStorage: ${secret}`);
  }
  assert.match(lsText, /Локальный просмотр завершён\./);

  // 3) Новая версия home_chats.mjs УЖЕ маскирует команду «ПК, напечатай ...» в localStorage и заголовке чата!
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'ПК, напечатай MY_SECRET_PASSWORD_555';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.some(m => m.text && m.text.includes("MY_SECRET_PASSWORD_555"))'), 'typed secret sent');
  const pwdTurn = await page.evaluate('window.__pcTest.wsSent.find(m => m.text && m.text.includes("MY_SECRET_PASSWORD_555")).id');
  await page.evaluate(`window.__pcTest.receive({ type: 'chat.done', id: ${JSON.stringify(pwdTurn)}, text: 'Напечатано', memory_scope: 'user' })`);
  await wait(50);
  const lsWithPwd = await page.evaluate('localStorage.getItem("astra_chat_history_v1")');
  assert.equal(lsWithPwd.includes('MY_SECRET_PASSWORD_555'), false, 'Команда «ПК, напечатай …» не должна сохраняться в localStorage');
  assert.match(lsWithPwd, /Управление ПК/);

  // При возврате в чат проверяем payload new_conversation: localPreview теперь исключён (исправлен D7b!).
  await page.click('#btn-new-chat');
  await wait(50);
  await page.click('#chat-thread-list button[data-thread-id]');
  await until(() => page.evaluate('window.__pcTest.newConversationCalls.length >= 2'), 'thread reopened');
  const reopenedHistory = JSON.stringify(await page.evaluate('window.__pcTest.newConversationCalls.at(-1).history'));
  assert.equal(reopenedHistory.includes('PRIVATE_LOCAL_OCR_777'), false, 'localPreview не должен попадать в payload new_conversation');
  assert.equal(reopenedHistory.includes('MY_SECRET_PASSWORD_555'), false, 'Команда «ПК, напечатай …» не должна попадать в payload new_conversation');
});

test('Реальный Dashboard (Edge, подмена pywebview/WS): размеры 1366×768 и 1024×640 при 100% и 125%, длинные заголовки, пустой список, диалог Windows', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({ jarvisAvailable: false }), shotsDir);
  const viewports = [
    { name: '1366x768-100', w: 1366, h: 768, dpr: 1, save: true },
    { name: '1366x768-125-hidpi', w: 1366, h: 768, dpr: 1.25, save: false },
    { name: '1366x768-125-win', w: 1093, h: 614, dpr: 1.25, save: true },
    { name: '1024x640-100', w: 1024, h: 640, dpr: 1, save: true },
    { name: '1024x640-125-hidpi', w: 1024, h: 640, dpr: 1.25, save: false },
    { name: '1024x640-125-win', w: 819, h: 512, dpr: 1.25, save: true },
  ];
  const selectors = [
    '.nav-tab-btn',
    '#chat-history-toggle',
    '#btn-new-chat',
    '#chat-details-toggle',
    '#btn-clear-chat',
    '#composer-tools button',
    '#composer-tools label.screen-consent',
    '#chat-form button',
    '#home-shortcuts button',
  ];

  const layoutIssues = [];

  for (const vp of viewports) {
    await page.setViewport(vp.w, vp.h, vp.dpr);
    await page.navigate('dashboard/dashboard.html');
    await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), `ready ${vp.name}`);

    // A) Пустой чат + пустая история + открытое меню «Плюс».
    await page.click('#chat-history-toggle');
    await page.click('#composer-tools-toggle');
    await settleAnimations(page);
    assert.equal(await page.content('#chat-threads-empty'), 'Здесь появятся ваши чаты.');
    const emptyReport = await checkLayout(page, `${vp.name}-empty`, selectors);
    if (emptyReport.rootOverflowX > 1 || emptyReport.clipped.length || emptyReport.overlaps.length || emptyReport.hiddenZero.length) {
      layoutIssues.push(emptyReport);
    }
    if (vp.save) await saveShot(page, `layout-${vp.name}-empty-plus`);

    // B) Длинный заголовок, обе боковые панели, вложения, поиск без результатов, Stop.
    const longTitle = 'ОченьДлинноеНазваниеОкнаИДиалогаБезПробелов_1234567890_'.repeat(4);
    await page.evaluate(`{
      const input = document.getElementById('chat-input-text');
      input.value = ${JSON.stringify(longTitle)};
      input.dispatchEvent(new Event('input', { bubbles: true }));
      const dt = new DataTransfer();
      dt.items.add(new File(['abc'], 'ОченьДлинноеИмяВложенногоСкриншотаОкнаПриложения_2026_12_20.txt'));
      document.querySelector('.conversation-main').dispatchEvent(new DragEvent('drop', { dataTransfer: dt }));
    }`);
    await until(() => page.evaluate('document.querySelectorAll("#chat-files .file-card").length === 1'), 'long file');
    await page.click('#btn-send-chat');
    await until(() => page.evaluate('!document.getElementById("btn-stop-chat").hidden'), 'stop shown');
    await page.click('#chat-details-toggle');
    await page.click('#composer-tools-toggle');
    await page.evaluate(`{
      const s = document.getElementById('chat-search');
      s.value = 'несуществующий_запрос_xyz';
      s.dispatchEvent(new Event('input', { bubbles: true }));
    }`);
    await settleAnimations(page);
    assert.equal(await page.content('#chat-threads-empty'), 'Ничего не найдено.');
    const fullReport = await checkLayout(page, `${vp.name}-active`, selectors);
    if (fullReport.rootOverflowX > 1 || fullReport.clipped.length || fullReport.overlaps.length || fullReport.hiddenZero.length) {
      layoutIssues.push(fullReport);
    }
    // Фиксируем фактическую высоту области переписки и перенос «Новый чат» для отчёта.
    const metrics = await page.evaluate(`({
      historyHeight: Math.round(document.getElementById('chat-history-box').getBoundingClientRect().height),
      newChatHeight: Math.round(document.getElementById('btn-new-chat').getBoundingClientRect().height),
      newChatLines: Math.round(document.getElementById('btn-new-chat').getBoundingClientRect().height / 18),
    })`);
    if (vp.name === '1024x640-125-win') {
      t.diagnostic(`819x512 (1024x640@125%) с открытым «Плюс»: chat-history=${metrics.historyHeight}px, btn-new-chat height=${metrics.newChatHeight}px`);
    }
    if (vp.save) await saveShot(page, `layout-${vp.name}-active-panels`);

    // C) Диалог «Управление Windows» на вкладке «Команды» (кнопки выключены без execute_jarvis_action).
    if (vp.name === '1024x640-100' || vp.name === '1024x640-125-win') {
      await page.click('.nav-tab-btn[data-tab="flows"]');
      await page.click('#command-system');
      await until(() => page.evaluate('document.getElementById("jarvis-commands").open'), 'jarvis open');
      const disabledAll = await page.evaluate('[...document.querySelectorAll(".btn-jarvis-cmd")].every(b => b.disabled)');
      assert.equal(disabledAll, true);
      assert.match(await page.content('#jarvis-feedback'), /недоступны/);
      const dlgReport = await checkLayout(page, `${vp.name}-jarvis`, ['#jarvis-commands button']);
      if (dlgReport.rootOverflowX > 1 || dlgReport.clipped.length || dlgReport.overlaps.length || dlgReport.hiddenZero.length) {
        layoutIssues.push(dlgReport);
      }
      const flowsSidebarOverflow = await page.evaluate('(() => { const s = document.querySelector(".commands-sidebar"); return { sw: s.scrollWidth, cw: s.clientWidth }; })()');
      if (flowsSidebarOverflow.sw > flowsSidebarOverflow.cw + 1) {
        t.diagnostic(`${vp.name} .commands-sidebar scrollWidth=${flowsSidebarOverflow.sw} > clientWidth=${flowsSidebarOverflow.cw}`);
      }
      if (vp.save) await saveShot(page, `layout-${vp.name}-jarvis-dialog`);
      await sendKey(page, 'Escape', 'Escape', 27);
    }
  }

  assert.deepEqual(layoutIssues, [], `Найдены дефекты вёрстки/обрезки: ${JSON.stringify(layoutIssues, null, 2)}`);
});

test('Реальный Dashboard (Edge, подмена pywebview/WS): клавиатурная доступность Tab / Enter / Space / focus-visible / Esc', { skip: !existsSync(edge) }, async (t) => {
  const page = await openEdgeStable(t, installWith({ provider: 'deepseek', offline: false }), shotsDir);
  await page.setViewport(1024, 640, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');
  await wait(80);

  // Проходим Tab до #composer-tools-toggle и открываем меню Enter.
  const visited = [];
  for (let i = 0; i < 20; i++) {
    await sendKey(page, 'Tab', 'Tab', 9);
    const id = await page.evaluate('document.activeElement?.id || document.activeElement?.tagName');
    visited.push(id);
    if (id === 'composer-tools-toggle') break;
  }
  assert.ok(visited.includes('composer-tools-toggle'), `Tab должен достигать #composer-tools-toggle: ${visited.join(' -> ')}`);

  const focusStyle = await page.evaluate(`(() => {
    const s = getComputedStyle(document.activeElement);
    return { outlineStyle: s.outlineStyle, outlineWidth: s.outlineWidth, boxShadow: s.boxShadow };
  })()`);
  assert.ok(focusStyle.outlineStyle !== 'none' || focusStyle.boxShadow !== 'none', 'Кнопка в фокусе должна иметь видимую обводку');

  await sendKey(page, 'Enter', 'Enter', 13, '\r');
  await until(() => page.evaluate('!document.getElementById("composer-tools").hidden'), 'plus opened by Enter');

  // Исправлен D9: при открытии «Плюс» фокус сразу переносится на #attach-files,
  // поэтому прямой Tab переходит на #attach-screen и дальше по всем пунктам меню!
  assert.equal(await page.evaluate('document.activeElement?.id'), 'attach-files');
  let reachedPcControl = false;
  let reachedPcHelp = false;
  let reachedConsent = false;
  for (let i = 0; i < 12; i++) {
    await sendKey(page, 'Tab', 'Tab', 9);
    const id = await page.evaluate('document.activeElement?.id');
    if (id === 'chat-control-pc') reachedPcControl = true;
    if (id === 'chat-pc-help') reachedPcHelp = true;
    if (id === 'screen-cloud') {
      reachedConsent = true;
      break;
    }
  }
  assert.equal(reachedPcControl, true, 'Прямой Tab должен достигать #chat-control-pc');
  assert.equal(reachedPcHelp, true, 'Прямой Tab должен достигать #chat-pc-help');
  assert.equal(reachedConsent, true, 'Прямой Tab должен достигать #screen-cloud');

  await sendKey(page, ' ', 'Space', 32, ' ');
  await until(() => page.evaluate('document.getElementById("screen-cloud").checked === true'), 'consent toggled by Space');

  // Проверяем возврат фокуса в #chat-input-text после Enter на #chat-pc-help.
  await page.evaluate('document.getElementById("chat-pc-help").focus()');
  await sendKey(page, 'Enter', 'Enter', 13, '\r');
  assert.equal(await page.evaluate('document.getElementById("composer-tools").hidden'), true);
  assert.equal(await page.evaluate('document.getElementById("chat-input-text").value'), 'Покажи команды ПК');
  assert.equal(await page.evaluate('document.activeElement.id'), 'chat-input-text');

  // Esc закрывает #jarvis-commands.
  await page.click('.nav-tab-btn[data-tab="flows"]');
  await page.click('#command-system');
  await until(() => page.evaluate('document.getElementById("jarvis-commands").open'), 'jarvis modal open');
  await sendKey(page, 'Escape', 'Escape', 27);
  await until(() => page.evaluate('!document.getElementById("jarvis-commands").open'), 'jarvis modal closed by Esc');
});

test('[КОНТРАКТ/ПОДМЕНА, НЕ РЕАЛЬНЫЙ PC UI] Регрессионный стенд протокола выбора окна, согласия на кадр и подтверждения PC-действий', { skip: !existsSync(edge) }, async (t) => {
  const profile = await mkdtemp(join(tmpdir(), 'astra-ui-'));
  const { command } = await startBrowser(profile, t);
  await command('Page.enable');
  await command('Runtime.enable');
  const { frameTree } = await command('Page.getFrameTree');
  const html = `<!doctype html>
  <html lang="ru">
  <head>
    <meta charset="utf-8">
    <style>
      body { font-family: system-ui, sans-serif; background: #141418; color: #f4f3f7; margin: 0; padding: 16px; box-sizing: border-box; }
      .card { max-width: 520px; border: 1px solid #3c3e48; border-radius: 14px; padding: 16px; background: #1e1f26; }
      .badge { display: inline-block; font-size: 11px; color: #9ec5fe; border: 1px solid #3a5b8c; border-radius: 99px; padding: 2px 8px; margin-bottom: 8px; }
      h1 { font-size: 17px; margin: 0 0 10px; }
      .list { display: grid; gap: 6px; margin-bottom: 12px; }
      .win-btn { display: flex; justify-content: space-between; gap: 10px; width: 100%; min-width: 0; text-align: left; padding: 8px 10px; border-radius: 10px; border: 1px solid #3c3e48; background: #262832; color: #f4f3f7; cursor: pointer; }
      .win-btn[aria-pressed="true"] { border-color: #5eead4; background: #193033; }
      .win-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
      .win-id { color: #a1a1aa; font-family: monospace; flex: none; }
      #action-details { max-height: 92px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; background: #111216; border: 1px solid #333640; border-radius: 8px; padding: 8px; font: 12px/1.4 monospace; margin: 8px 0; }
      .consent { display: flex; gap: 8px; align-items: flex-start; font-size: 12px; color: #d4d4d8; margin: 8px 0; }
      .row { display: flex; flex-wrap: wrap; gap: 8px; justify-content: flex-end; margin-top: 12px; }
      button.act { padding: 7px 12px; border-radius: 9px; border: 1px solid #3c3e48; background: #2b2e3a; color: #f4f3f7; cursor: pointer; }
      button.act:disabled { opacity: .45; cursor: default; }
      button.pri { background: #2dd4bf; color: #091314; border-color: transparent; font-weight: 600; }
      button.stop { background: #471c26; color: #fda4af; border-color: #7f1d32; margin-right: auto; }
      button:focus-visible, input:focus-visible { outline: 2px solid #5eead4; outline-offset: 2px; }
      #status { font-size: 12px; color: #a1a1aa; margin-top: 8px; }
    </style>
  </head>
  <body>
    <main class="card" role="dialog" aria-labelledby="dlg-title">
      <span class="badge">КОНТРАКТНЫЙ МАКЕТ · НЕ РЕАЛЬНЫЙ PC UI</span>
      <h1 id="dlg-title">Управление ПК</h1>
      <div id="window-list" class="list" role="listbox" aria-label="Выбор целевого окна"></div>
      <p id="window-empty" hidden>Доступные окна не найдены.</p>
      <label class="consent"><input id="frame-consent" type="checkbox"> <span id="consent-label"></span></label>
      <section id="approval" hidden>
        <div id="action-title"></div>
        <pre id="action-details" tabindex="0"></pre>
        <div id="scroll-hint" style="font-size:11px;color:#fbbf24"></div>
      </section>
      <div class="row">
        <button id="btn-stop" class="act stop" type="button">Остановить</button>
        <button id="btn-deny" class="act" type="button">Отклонить</button>
        <button id="btn-allow" class="act pri" type="button" disabled>Разрешить</button>
      </div>
      <p id="status" role="status"></p>
    </main>
    <script>
      const reveal = (text) => String(text)
        .replace(/\\r\\n?|\\n/g, '↵\\n')
        .replace(/\\t/g, '⇥')
        .replace(/[\\u0000-\\u0008\\u000B\\u000C\\u000E-\\u001F\\u202A-\\u202E\\u2066-\\u2069]/g,
          c => '[U+' + c.codePointAt(0).toString(16).toUpperCase().padStart(4, '0') + ']');

      const log = (window.__contract = { events: [], selectedWindowId: null, closed: false, shownAt: 0, read: false, wsOnline: true, chatId: 'chat-1' });
      const byId = id => document.getElementById(id);

      function updateAllow() {
        byId('btn-allow').disabled = log.closed || !log.wsOnline || !log.selectedWindowId || !byId('frame-consent').checked || !log.read;
      }
      function updateConsentLabel() {
        const win = (log.windows || []).find(w => w.id === log.selectedWindowId);
        byId('consent-label').textContent = win
          ? 'Передавать кадры окна «' + win.title + '» (' + win.id + ') в модель ' + log.provider + ' (' + log.model + ') только для этого запроса до остановки.'
          : 'Сначала выберите целевое окно. Кадры не передаются без вашего согласия.';
      }
      function finish(reason) {
        if (log.closed) return;
        log.closed = true;
        log.events.push({ type: reason, windowId: log.selectedWindowId });
        byId('status').textContent = 'Состояние: ' + reason;
        byId('btn-allow').disabled = true;
        byId('btn-deny').disabled = true;
        byId('frame-consent').disabled = true;
      }

      window.loadContract = ({ windows, provider, model, actionTitle, details }) => {
        Object.assign(log, { windows, provider, model, selectedWindowId: null, closed: false, shownAt: performance.now(), read: false, wsOnline: true, chatId: 'chat-1', events: [] });
        byId('frame-consent').checked = false;
        byId('frame-consent').disabled = false;
        byId('btn-deny').disabled = false;
        const list = byId('window-list');
        list.replaceChildren();
        byId('window-empty').hidden = windows.length > 0;
        for (const w of windows) {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'win-btn';
          btn.setAttribute('aria-pressed', 'false');
          btn.dataset.windowId = w.id;
          const t = document.createElement('span'); t.className = 'win-title'; t.textContent = w.title;
          const i = document.createElement('span'); i.className = 'win-id'; i.textContent = w.id;
          btn.append(t, i);
          btn.onclick = () => {
            log.selectedWindowId = w.id;
            for (const other of list.children) other.setAttribute('aria-pressed', String(other === btn));
            updateConsentLabel();
            updateAllow();
          };
          list.append(btn);
        }
        updateConsentLabel();
        const box = byId('action-details');
        byId('action-title').textContent = actionTitle;
        box.textContent = reveal(details);
        byId('approval').hidden = false;
        box.scrollTop = 0;
        const checkRead = () => {
          log.read = box.scrollHeight - box.clientHeight - box.scrollTop <= 2;
          byId('scroll-hint').textContent = log.read ? '' : 'Прокрутите текст до конца перед разрешением.';
          updateAllow();
        };
        box.onscroll = checkRead;
        checkRead();
      };
      byId('frame-consent').onchange = updateAllow;
      byId('btn-allow').onclick = () => {
        if (log.closed || byId('btn-allow').disabled) return;
        if (performance.now() - log.shownAt < 400) {
          log.events.push({ type: 'ignored-too-fast' });
          byId('status').textContent = 'Слишком быстрое нажатие проигнорировано (защита 400 мс).';
          return;
        }
        finish('allow');
      };
      byId('btn-deny').onclick = () => finish('deny');
      byId('btn-stop').onclick = () => finish('stop');
      window.simulateDisconnect = () => { log.wsOnline = false; finish('ws-disconnected'); };
      window.simulateChatSwitch = () => { log.chatId = 'chat-2'; finish('chat-switched'); };
      document.addEventListener('keydown', e => { if (e.key === 'Escape') finish('escape'); });
    </script>
  </body>
  </html>`;
  await command('Page.setDocumentContent', { frameId: frameTree.frame.id, html });
  await command('Emulation.setDeviceMetricsOverride', { width: 819, height: 512, deviceScaleFactor: 1.25, mobile: false });

  const evalJs = async (expression) => {
    const r = await command('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.text);
    return r.result.value;
  };

  // 1) Пустой список окон — «Разрешить» заблокировано.
  await evalJs('window.loadContract({ windows: [], provider: "DeepSeek", model: "deepseek-chat", actionTitle: "Клик", details: "ok" })');
  assert.equal(await evalJs('document.getElementById("window-empty").hidden'), false);
  assert.equal(await evalJs('document.getElementById("btn-allow").disabled'), true);

  // 2) Два окна с одинаковым заголовком + XSS + длинное название + длинный текст с \u202E.
  const longText = 'Начало\u202E\t' + 'строка\n'.repeat(25) + 'КОНЕЦ';
  await evalJs(`window.loadContract({
    windows: [
      { id: 'hwnd-101', title: 'Блокнот <img src=x onerror="window.__xss=99"> — очень длинный заголовок '.repeat(2) },
      { id: 'hwnd-202', title: 'Блокнот <img src=x onerror="window.__xss=99"> — очень длинный заголовок '.repeat(2) },
    ],
    provider: 'Gemini', model: 'gemini-vision',
    actionTitle: 'Напечатать текст',
    details: ${JSON.stringify(longText)},
  })`);
  assert.equal(await evalJs('window.__xss ?? null'), null);
  assert.equal(await evalJs('document.querySelectorAll("#window-list img").length'), 0);
  assert.match(await evalJs('document.getElementById("action-details").textContent'), /\[U\+202E\]/);
  assert.match(await evalJs('document.getElementById("action-details").textContent'), /⇥/);
  assert.match(await evalJs('document.getElementById("action-details").textContent'), /↵/);

  // Выбираем второе окно и отмечаем согласие — «Разрешить» всё ещё заблокировано до прокрутки!
  await evalJs('document.querySelector("[data-window-id=hwnd-202]").click(); document.getElementById("frame-consent").click();');
  assert.match(await evalJs('document.getElementById("consent-label").textContent'), /hwnd-202/);
  assert.match(await evalJs('document.getElementById("consent-label").textContent'), /Gemini/);
  assert.equal(await evalJs('document.getElementById("btn-allow").disabled'), true);

  // Прокрутка до конца -> клик < 400 мс отклоняется -> ждём -> отменяем Esc.
  await evalJs('const b = document.getElementById("action-details"); b.scrollTop = b.scrollHeight; b.dispatchEvent(new Event("scroll"));');
  assert.equal(await evalJs('document.getElementById("btn-allow").disabled'), false);
  await evalJs('document.getElementById("btn-allow").click()');
  assert.deepEqual(await evalJs('window.__contract.events.map(e => e.type)'), ['ignored-too-fast']);
  if (shotsDir) {
    await mkdir(shotsDir, { recursive: true });
    await wait(120);
    const { data } = await command('Page.captureScreenshot', { format: 'png' });
    await writeFile(join(shotsDir, 'mock-contract-pc-approval-819x512.png'), Buffer.from(data, 'base64'));
  }
  await wait(450);
  await command('Input.dispatchKeyEvent', { type: 'rawKeyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await command('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await wait(30);
  await evalJs('document.getElementById("btn-allow").click()');
  assert.deepEqual(await evalJs('window.__contract.events.map(e => e.type)'), ['ignored-too-fast', 'escape']);
  assert.equal(await evalJs('window.__contract.selectedWindowId'), 'hwnd-202');

  // Смена чата и потеря WS также блокируют подтверждение.
  await evalJs('window.loadContract({ windows: [{ id: "h1", title: "App" }], provider: "P", model: "M", actionTitle: "T", details: "ok" }); document.querySelector("[data-window-id=h1]").click(); document.getElementById("frame-consent").click(); window.simulateChatSwitch(); document.getElementById("btn-allow").click();');
  assert.deepEqual(await evalJs('window.__contract.events.map(e => e.type)'), ['chat-switched']);

  await evalJs('window.loadContract({ windows: [{ id: "h1", title: "App" }], provider: "P", model: "M", actionTitle: "T", details: "ok" }); document.querySelector("[data-window-id=h1]").click(); document.getElementById("frame-consent").click(); window.simulateDisconnect(); document.getElementById("btn-allow").click();');
  assert.deepEqual(await evalJs('window.__contract.events.map(e => e.type)'), ['ws-disconnected']);

  // Очистка — startBrowser сам удаляет профиль.
});

test('Реальный PC UI Astra (#pc-review, Edge, подмена pywebview/WS): выбор окна, облачное согласие, превью с точкой и отказ', { skip: !existsSync(edge) || !hasRealPcUi }, async (t) => {
  const page = await openEdgeStable(t, installWith({ pcPreviewJpeg: TINY_JPEG_B64, delayPcPreview: true }), shotsDir);
  await page.setViewport(819, 512, 1.25);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');

  // Отправляем явную PC-команду.
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'ПК, клик 120 80';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.some(m => m.type === "chat.send")'), 'pc turn sent');
  const turnId = await page.evaluate('window.__pcTest.wsSent.find(m => m.type === "chat.send").id');

  // 1) Два окна с одинаковым заголовком.
  const token1 = '11111111111111111111111111111111';
  await page.evaluate(`window.__pcTest.receive({
    type: 'pc.review', id: ${JSON.stringify(turnId)}, token: '${token1}',
    windows: ['notepad.exe — Безымянный', 'notepad.exe — Безымянный'],
    preview: false, cloud: 'Кадры окна уйдут в Gemini (gemini-2.5-flash)',
    description: 'Напечатать текст в Блокноте',
  })`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'pc-review open');
  assert.equal(await page.evaluate('document.getElementById("pc-title").textContent'), 'Разрешить анализ окна?');
  assert.equal(await page.evaluate('document.getElementById("pc-cloud").hidden'), false);
  assert.equal(await page.evaluate('document.getElementById("pc-allow").textContent'), 'Разрешить для задачи');
  assert.equal(await page.evaluate('document.getElementById("pc-allow").disabled'), true);
  assert.equal(await page.evaluate('document.activeElement.id'), 'pc-deny', 'autofocus должен быть на «Отмена»');
  const opts = await page.evaluate('[...document.getElementById("pc-window").options].map(o => ({ v: o.value, t: o.textContent }))');
  assert.equal(opts.length, 3);
  assert.notEqual(opts[1].t, opts[2].t, 'Окна с одинаковым заголовком должны иметь разные метки');

  // Выбираем второе окно -> разрешаем (проверка вёрстки 819x512).
  await page.evaluate(`{
    const s = document.getElementById('pc-window');
    s.value = '1';
    s.dispatchEvent(new Event('change'));
  }`);
  assert.equal(await page.evaluate('document.getElementById("pc-allow").disabled'), false);
  const cloudDlgReport = await checkLayout(page, 'pc-review-cloud-819x512', ['#pc-review button', '#pc-window']);
  assert.deepEqual(cloudDlgReport.clipped, []);
  await saveShot(page, 'real-pc-review-cloud-819x512');

  // Синтетический недоверенный клик по #pc-allow игнорируется (event.isTrusted === false).
  await page.evaluate('document.getElementById("pc-allow").dispatchEvent(new MouseEvent("click", { bubbles: true }))');
  assert.equal(await page.evaluate('window.__pcTest.pcResolveCalls.length'), 0);

  // Реальный клик через CDP после защиты от случайного клика при показе окна.
  await wait(320);
  const allowBox = await page.evaluate('(() => { const r = document.getElementById("pc-allow").getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()');
  await page.command('Input.dispatchMouseEvent', { type: 'mousePressed', button: 'left', x: allowBox.x, y: allowBox.y, clickCount: 1 });
  await page.command('Input.dispatchMouseEvent', { type: 'mouseReleased', button: 'left', x: allowBox.x, y: allowBox.y, clickCount: 1 });
  await until(() => page.evaluate('window.__pcTest.pcResolveCalls.length === 1'), 'trusted allow resolved');
  assert.deepEqual(await page.evaluate('window.__pcTest.pcResolveCalls[0]'), { token: token1, index: 1 });
  assert.equal(await page.evaluate('document.getElementById("pc-review").open'), false);
  assert.equal(await page.evaluate('document.getElementById("pc-description").textContent'), '');

  // 2) Превью действия с точкой и длинным заголовком окна.
  const token2 = '22222222222222222222222222222222';
  const longWin = 'notepad.exe — ' + 'ОченьДлинныйЗаголовокОкнаБезПробелов_'.repeat(5);
  await page.evaluate(`window.__pcTest.receive({
    type: 'pc.review', id: ${JSON.stringify(turnId)}, token: '${token2}',
    windows: [${JSON.stringify(longWin)}],
    preview: true, point: [0.4, 0.6],
    description: 'Щёлкнуть (120, 80)',
  })`);
  await until(() => page.evaluate('window.__pcTest.pendingResolvers.pcPreview !== null'), 'pc_preview pending');
  assert.equal(await page.evaluate('document.getElementById("pc-window").disabled'), true);
  assert.equal(await page.evaluate('document.getElementById("pc-allow").disabled'), true, 'Кнопка выключена до загрузки превью');
  await page.evaluate(`window.__pcTest.pendingResolvers.pcPreview(${JSON.stringify(TINY_JPEG_B64)}); window.__pcTest.pendingResolvers.pcPreview = null;`);
  await until(() => page.evaluate('!document.getElementById("pc-picture").hidden && !document.getElementById("pc-allow").disabled'), 'preview ready');
  const markerPos = await page.evaluate('(() => { const s = document.querySelector("#pc-picture span"); return { hidden: s.hidden, left: s.style.left, top: s.style.top }; })()');
  assert.deepEqual(markerPos, { hidden: false, left: '40%', top: '60%' });
  await saveShot(page, 'real-pc-review-preview-819x512');
  const prevDlgReport = await checkLayout(page, 'pc-review-preview-819x512', ['#pc-review button', '#pc-window']);
  assert.deepEqual(prevDlgReport.clipped, []);

  // Отказ по Esc очищает диалог и вызывает resolve_pc_review(token2, null).
  await sendKey(page, 'Escape', 'Escape', 27);
  await until(() => page.evaluate('window.__pcTest.pcResolveCalls.length === 2'), 'deny by Esc');
  assert.deepEqual(await page.evaluate('window.__pcTest.pcResolveCalls[1]'), { token: token2, index: null });
  assert.equal(await page.evaluate('document.querySelector("#pc-picture img").getAttribute("src")'), null);

  // 3) Ошибка pc_preview (fail-closed): кнопка «Выполнить» остаётся выключенной.
  const token3 = '33333333333333333333333333333333';
  await page.evaluate(`{
    window.__pcTest.opts.delayPcPreview = false;
    window.__pcTest.opts.failPcPreview = true;
    window.__pcTest.receive({
      type: 'pc.review', id: ${JSON.stringify(turnId)}, token: '${token3}',
      windows: ['calc.exe — Калькулятор'], preview: true, description: 'Щёлкнуть',
    });
  }`);
  await until(() => page.evaluate('document.getElementById("pc-note").textContent.includes("Снимок недоступен")'), 'preview error shown');
  assert.equal(await page.evaluate('document.getElementById("pc-allow").disabled'), true);
  await page.click('#pc-deny');
  await until(() => page.evaluate('window.__pcTest.pcResolveCalls.length === 3'), 'deny after preview fail');
  assert.deepEqual(await page.evaluate('window.__pcTest.pcResolveCalls[2]'), { token: token3, index: null });

  // 4) Невалидный pc.review (пустой список окон) вызывает stop_pc_control().
  await page.evaluate(`window.__pcTest.receive({
    type: 'pc.review', id: ${JSON.stringify(turnId)}, token: '44444444444444444444444444444444',
    windows: [], preview: false, description: 'bad',
  })`);
  await until(() => page.evaluate('window.__pcTest.pcStopCalls >= 1'), 'invalid review stops pc');
  assert.equal(await page.evaluate('document.getElementById("pc-review").open'), false);
});

test('Реальный PC UI Astra (#pc-review, Edge, подмена pywebview/WS): XSS, bidi, утечки, Esc/Stop/смена чата/потеря WS и гонка после Esc', { skip: !existsSync(edge) || !hasRealPcUi }, async (t) => {
  const page = await openEdgeStable(t, installWith({ pcPreviewJpeg: TINY_JPEG_B64 }), shotsDir);
  await page.setViewport(1024, 640, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');

  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'ПК, напечатай привет';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.some(m => m.type === "chat.send")'), 'pc turn');
  const turnId = await page.evaluate('window.__pcTest.wsSent.find(m => m.type === "chat.send").id');

  // 1) XSS + невидимый \u202E + нет утечки токена/кадра/описания в localStorage.
  const tokXss = '55555555555555555555555555555555';
  const xssWin = 'app — <img src=x onerror="window.__xss=51"><b>win</b>';
  const xssDesc = 'Напечатать «SECRET_PC_TEXT_42 <script>window.__xss=52</script>\u202E»';
  await page.evaluate(`window.__pcTest.receive({
    type: 'pc.review', id: ${JSON.stringify(turnId)}, token: '${tokXss}',
    windows: [${JSON.stringify(xssWin)}], preview: true,
    cloud: '<svg onload="window.__xss=53">cloud',
    description: ${JSON.stringify(xssDesc)},
  })`);
  await until(() => page.evaluate('!document.getElementById("pc-picture").hidden'), 'xss pc preview loaded');
  const sec = await page.evaluate(`({
    xss: window.__xss ?? null,
    badEls: document.querySelectorAll('#pc-review #pc-description img, #pc-review #pc-description script, #pc-review #pc-cloud svg, #pc-review #pc-target b').length,
    desc: document.getElementById('pc-description').textContent,
    ls: JSON.stringify(Object.fromEntries(Object.entries(localStorage))),
    ss: JSON.stringify(Object.fromEntries(Object.entries(sessionStorage))),
  })`);
  assert.equal(sec.xss, null);
  assert.equal(sec.badEls, 0);
  // Исправлен P3: visible() в pc_control.mjs раскрывает \u202E как [U+202E].
  assert.equal(sec.desc, xssDesc.replace('\u202E', '[U+202E]'));
  assert.equal(sec.ls.includes(tokXss), false);
  assert.equal(sec.ls.includes('SECRET_PC_TEXT_42'), false);
  assert.equal(sec.ls.includes(TINY_JPEG_B64), false);
  assert.equal(sec.ss.includes(tokXss), false);

  // 2) Чужой id игнорируется; смена чата закрывает #pc-review и вызывает stop_pc_control().
  await page.click('#pc-deny');
  await wait(40);
  await page.evaluate(`window.__pcTest.receive({
    type: 'pc.review', id: 'foreign-turn', token: '66666666666666666666666666666666',
    windows: ['other'], preview: false, description: 'Чужой',
  })`);
  await wait(40);
  assert.equal(await page.evaluate('document.getElementById("pc-review").open'), false);

  // 3) Исправлен P4: Esc при active && !pending нажимает #btn-stop-chat -> stop_pc_control() + turn.cancel + turn.stopping=true!
  await sendKey(page, 'Escape', 'Escape', 27);
  await until(() => page.evaluate('window.__pcTest.pcStopCalls === 1 && window.__pcTest.wsSent.some(m => m.type === "turn.cancel")'), 'Esc stopped pc via btn-stop-chat');
  await page.evaluate(`window.__pcTest.receive({
    type: 'pc.review', id: ${JSON.stringify(turnId)}, token: '77777777777777777777777777777777',
    windows: ['notepad.exe — Тест'], preview: false, description: 'Поздний запрос после Esc',
  })`);
  await wait(60);
  assert.equal(await page.evaluate('document.getElementById("pc-review").open'), false, 'После Esc поздний pc.review должен быть заблокирован');

  // 4) Смена чата при открытом #pc-review закрывает его и вызывает stop_pc_control().
  await page.evaluate('document.getElementById("btn-new-chat").click()');
  await until(() => page.evaluate('window.__pcTest.newConversationCalls.length >= 2'), 'switched to clean chat');
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'ПК, нажми Tab';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send").length === 2'), 'second pc turn');
  const turnA = await page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send")[1].id');
  await page.evaluate(`window.__pcTest.receive({
    type: 'pc.review', id: ${JSON.stringify(turnA)}, token: '77777777777777777777777777777778',
    windows: ['notepad.exe — Перед сменой'], preview: false, description: 'Перед сменой чата',
  })`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'review open before chat switch');
  const stopsBeforeSwitch = await page.evaluate('window.__pcTest.pcStopCalls');
  await page.evaluate('document.getElementById("btn-new-chat").click()');
  await until(() => page.evaluate(`!document.getElementById("pc-review").open && window.__pcTest.pcStopCalls > ${stopsBeforeSwitch}`), 'chat switch closes pc review');

  // 5) Обрыв WS при открытом #pc-review закрывает его и вызывает stop_pc_control().
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'ПК, прокрути вниз';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send").length === 3'), 'third pc turn');
  const turn2 = await page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send")[2].id');
  await page.evaluate(`window.__pcTest.receive({
    type: 'pc.review', id: ${JSON.stringify(turn2)}, token: '88888888888888888888888888888888',
    windows: ['notepad.exe — Тест 2'], preview: false, description: 'Перед обрывом',
  })`);
  await until(() => page.evaluate('document.getElementById("pc-review").open'), 'review open before disconnect');
  const stopsBeforeDrop = await page.evaluate('window.__pcTest.pcStopCalls');
  await page.evaluate('window.__pcTest.disconnectWs()');
  await until(() => page.evaluate(`!document.getElementById("pc-review").open && window.__pcTest.pcStopCalls > ${stopsBeforeDrop}`), 'ws drop stops pc');

  // 6) Кнопка «Остановить» (#btn-stop-chat) ставит turn.stopping=true, поэтому поздний pc.review блокируется!
  await until(() => page.evaluate('window.__pcTest.sockets.length >= 2 && !document.getElementById("btn-send-chat").disabled'), 'ws back');
  await page.evaluate(`{
    const input = document.getElementById('chat-input-text');
    input.value = 'ПК, прокрути вверх';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }`);
  await page.click('#btn-send-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send").length === 4'), 'fourth pc turn');
  const turn3 = await page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "chat.send")[3].id');
  await page.click('#btn-stop-chat');
  await until(() => page.evaluate('window.__pcTest.wsSent.filter(m => m.type === "turn.cancel").length >= 2'), 'stop button sent cancel');
  await page.evaluate(`window.__pcTest.receive({
    type: 'pc.review', id: ${JSON.stringify(turn3)}, token: '99999999999999999999999999999999',
    windows: ['notepad.exe — Тест 3'], preview: false, description: 'После кнопки Стоп',
  })`);
  await wait(60);
  assert.equal(await page.evaluate('document.getElementById("pc-review").open'), false, 'После кнопки «Остановить» поздний pc.review должен быть заблокирован');
});

test('PC10 · WASAPI в нативной сборке сохраняет выбранный вход при переподключении', { skip: !existsSync(edge) }, async t => {
  const mic = 'Microphone (fifine Microphone)';
  const other = 'Микрофон (2- Fuxi-H3 )';
  const inputs = { devices: [mic, other], default: other, selected: mic, native: true, running: false, available: true };
  const page = await openEdgeStable(t, installWith({ inputs, offline: true }), shotsDir);
  await page.setViewport(1160, 780, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('document.getElementById("pf-devices")?.disabled === false'), 'mic ready');
  await page.evaluate("document.querySelector('[data-tab=settings]').click();" +
    "[...document.querySelectorAll('#settings-pages button')].find(b=>b.dataset.section===document.getElementById('pf-microphone').closest('section').id).click()");
  assert.equal(await page.evaluate('document.getElementById("pf-microphone").disabled'), false);
  assert.equal(await page.evaluate('document.getElementById("pf-microphone").selectedOptions[0].text'), mic);
  assert.equal(await page.content('#pf-mic-device'), 'Вход WASAPI · ' + mic);
  await saveShot(page, 'pc10-native-input');
  const refresh = async devices => {
    await page.evaluate("window.__pcTest.opts.inputs.devices=" + JSON.stringify(devices) +
      ";document.getElementById('pf-devices').click()");
    await until(() => page.evaluate('!document.getElementById("pf-devices").disabled'), 'refresh');
  };
  await refresh([other]);
  assert.equal(await page.evaluate('document.getElementById("pf-microphone").value'), mic);
  assert.match(await page.content('#pf-mic-device'), /не подключено/u);
  await refresh([other, mic]);
  assert.equal(await page.evaluate('document.getElementById("pf-microphone").selectedOptions[0].text'), mic);
  await page.evaluate("document.getElementById('pf-microphone').value=" + JSON.stringify(other) +
    ";document.getElementById('pf-save').click()");
  await until(() => page.evaluate("window.__pcTest.apiCalls.some(r=>r[0]==='save_profile')"), 'saved');
  assert.equal(await page.evaluate('window.__pcTest.profile.microphone'), other);
  assert.equal(await page.evaluate("window.__pcTest.apiCalls.some(r=>r[0]==='toggle_offline_stt')"), false);
});

test('PC10 · выделение, мессенджер и локальные серии распознаются до записи истории', () => {
  for (const request of ['Посмотри', 'Астра, посмотрю что тут написано я это выделил',
    'посмотри, что здесь написано. Я это выделила!', 'Переведи выделенный текст на английский',
    'Посмотри, что я выделил, и переведи это на английский', 'Посмотри и переведи выделенное',
    'Астра нажмите правую кнопку мыши', 'Нажмите клавишу Энтер',
    'В окне Телеграма переведи выделенный текст на русский',
    'Астра, отправь сообщение: Добрый день', 'ПКМ', 'Нажми ЛКМ', 'В окне Telegram напиши сообщение: Привет',
    'Серия: ЛКМ 50 50; нажми Ctrl+A', 'Замени не отправленное сообщение на тест']) {
    assert.equal(isPCRequest(request), true, request);
  }
  for (const phrase of ['посмотрю', 'посмотри в интернете погоду', 'помоги написать сообщение', 'не отправь сообщение'])
    assert.equal(isPCRequest(phrase), false, phrase);
  for (const op of ['write', 'send', 'replace', 'send_draft', 'clear', 'edit', 'delete']) {
    const command = messageCommandText(op, 'Команда', 'Встреча в 15', 'Встреча в 16');
    assert.ok(isPCRequest(command) && command.includes('«Команда»'));
    assert.equal(command.includes('Встреча в 15'), ['edit', 'delete'].includes(op));
    assert.equal(command.includes('Встреча в 16'), ['write', 'send', 'replace', 'edit'].includes(op));
  }
  assert.throws(() => messageCommandText('write', '', '', 'текст\nEnter'));
});

test('PC10 · подготовка сообщения не отправляет текст, проверка показывает получателя', { skip: !existsSync(edge) }, async t => {
  const page = await openEdgeStable(t, installWith({}), shotsDir);
  await page.setViewport(1024, 640, 1);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');
  await page.click('#composer-tools-toggle');
  await page.click('#chat-messenger');
  assert.equal(await page.evaluate('document.querySelector("#message-draft").open'), true);
  assert.equal(await page.evaluate('document.querySelector("#message-operation").value'), 'write');
  await page.evaluate("document.getElementById('message-chat').value='Команда';" +
    "document.getElementById('message-operation').value='edit';document.getElementById('message-operation').onchange();" +
    "document.getElementById('message-original').value='Встреча в 15';document.getElementById('message-text').value='Встреча в 16'");
  await saveShot(page, 'pc10-message-compose');
  await page.click('#message-prepare');
  assert.equal(await page.evaluate('document.querySelector("#chat-input-text").value'),
    'ПК, Измени отправленное сообщение в чате «Команда» «Встреча в 15» на «Встреча в 16»');
  assert.equal(await page.evaluate('window.__pcTest.wsSent.some(m => m.type === "chat.send")'), false);
  await page.click('#btn-send-chat');
  await page.evaluate("{" +
    "const canvas = document.createElement('canvas');canvas.width=800;canvas.height=280;" +
    "const ctx=canvas.getContext('2d');ctx.fillStyle='#f2f6ff';ctx.fillRect(0,0,800,280);" +
    "ctx.font='bold 26px sans-serif';ctx.fillStyle='#262637';ctx.fillText('Команда',36,42);" +
    "ctx.fillStyle='#cbe4ff';ctx.fillRect(460,120,290,56);ctx.fillStyle='#214265';ctx.fillText('Встреча в 15',490,158);" +
    "window.__pcTest.opts.pcPreviewJpeg=canvas.toDataURL('image/jpeg').split(',')[1];" +
    "window.__pcTest.receive({type:'pc.review',id:window.__pcTest.wsSent.find(m=>m.type==='chat.send').id," +
    "token:'b'.repeat(32),windows:['test.exe — Тестовый чат'],preview:true,point:[.7,.53]," +
    "messageAction:'Сохранить правку',description:'Ваше сообщение «Встреча в 15». Новый текст «Встреча в 16».'});}");
  await until(() => page.evaluate('!document.getElementById("pc-picture").hidden'), 'message preview');
  assert.equal(await page.content('#pc-allow'), 'Сохранить правку');
  assert.equal(await page.content('#pc-title'), 'Проверьте чат и текст');
  assert.equal(await page.evaluate('document.getElementById("pc-modes").hidden'), true);
  assert.equal(await page.evaluate("JSON.stringify(localStorage).includes('Встреча в 15')"), false);
  await saveShot(page, 'pc10-message-review');
  await page.click('#pc-deny');
  assert.equal(await page.evaluate('document.querySelector("#pc-review").open'), false);
});

test('Вопросы об окне и составные команды отмечаются до записи истории', () => {
  for (const request of ['В окне Блокнот найди слово Привет и выдели его', 'Что видишь в окне?',
    'Астра, что видно в окне Блокнот?', 'Опиши окно', 'в окне Блокнот: пожалуйста, прочитай выделенное',
    'ПК, задача: напечатай Привет', 'Наведи курсор на надпись Готово']) {
    assert.ok(isPCRequest(request), request);
  }
  for (const text of ['В окне дома горит свет', 'Найди рецепт', 'Опиши картину']) {
    assert.equal(isPCRequest(text), false, text);
  }
});

test('Задача по окну сохраняет черновик и показывает обе точки перетаскивания', { skip: !existsSync(edge) }, async t => {
  const page = await openEdgeStable(t, installWith({}), shotsDir);
  await page.setViewport(1280, 800);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');
  await page.evaluate('document.querySelector("#chat-input-text").value = "Перетащи карточку в архив"');
  await page.click('#home-shortcuts [data-visual-pc]');
  await page.click('#composer-tools-toggle');
  await page.click('#composer-tools [data-visual-pc]');
  assert.equal(await page.evaluate('document.querySelector("#chat-input-text").value'),
    'ПК, задача: Перетащи карточку в архив');
  assert.equal(await page.evaluate('window.__pcTest.wsSent.some(m => m.type === "chat.send")'), false);
  await page.click('#btn-send-chat');
  await page.evaluate(`{
    const canvas = document.createElement('canvas');
    canvas.width = 1440;
    canvas.height = 810;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#f1f4f9';
    ctx.fillRect(0, 0, 1440, 810);
    ctx.fillStyle = '#dae7fc';
    ctx.fillRect(880, 360, 400, 300);
    ctx.fillStyle = '#334468';
    ctx.font = 'bold 44px sans-serif';
    ctx.fillText('Архив', 890, 335);
    ctx.fillText('Заметки', 95, 105);
    ctx.fillStyle = '#ffdf85';
    ctx.fillRect(100, 150, 520, 180);
    ctx.fillStyle = '#534120';
    ctx.font = '36px sans-serif';
    ctx.fillText('Планы на неделю', 126, 208);
    window.__pcTest.opts.pcPreviewJpeg = canvas.toDataURL('image/jpeg').split(',')[1];
    window.__drag = { type: 'pc.review', id: window.__pcTest.wsSent.find(m => m.type === 'chat.send').id,
      token: 'a'.repeat(32), windows: ['notes.exe — Доска'], preview: true, step: 2, limit: 5,
      point: [.25, .3], destination: [.75, .65], description: 'Перетащить (360, 243) → (1080, 526)' };
    window.__pcTest.receive(window.__drag);
  }`);
  await until(() => page.evaluate('!document.getElementById("pc-destination").hidden'), 'drag ends');
  assert.equal(await page.content('#pc-step'), 'Шаг 2 из 5');
  for (const [w, h, scale] of [[1280, 800, 1], [819, 512, 1.25], [920, 720, 1.5]]) {
    await page.setViewport(w, h, scale);
    const coords = await page.evaluate(`(() => {
      const box = document.querySelector('#pc-picture img').getBoundingClientRect();
      return [...document.querySelectorAll('#pc-picture span')].map(el => {
        const r = el.getBoundingClientRect();
        return [(r.left + r.width / 2 - box.left) / box.width, (r.top + r.height / 2 - box.top) / box.height];
      });
    })()`);
    assert.deepEqual(coords.map(p => p.map(v => Math.round(v * 100))), [[25, 30], [75, 65]]);
    await saveShot(page, 'drag-' + w);
    await page.click('#pc-zoom');
    assert.equal(await page.evaluate(`(() => {
      const img = document.querySelector('#pc-picture img');
      const box = document.querySelector('#pc-picture').getBoundingClientRect();
      const mark = document.querySelector('#pc-picture span').getBoundingClientRect();
      return img.clientWidth === 1440 && mark.left >= box.left && mark.right <= box.right &&
        mark.top >= box.top && mark.bottom <= box.bottom;
    })()`), true);
    await page.click('#pc-zoom');
  }
  await page.click('#pc-deny');
  assert.equal(await page.evaluate('document.querySelector("#pc-picture img").hasAttribute("src")'), false);
  assert.equal(await page.evaluate('document.querySelector("#pc-step").hidden'), true);
  assert.equal(await page.evaluate('JSON.stringify(localStorage).includes("Перетащи карточку")'), false);
  await page.evaluate(`window.__pcTest.receive({ ...window.__drag, token: 'b'.repeat(32), destination: [1.5, .6] })`);
  await until(() => page.evaluate('document.querySelector("#pc-note").textContent.includes("вне снимка")'), 'bad end');
  assert.equal(await page.evaluate('document.querySelector("#pc-allow").disabled'), true);
});

test('Автозадача и остановка распознаются до записи истории. Обычные вопросы остаются в чате', () => {
  for (const line of ['стоп', 'Астра, остановись!', 'останови управление', 'ПК, задача: перенеси текст',
    'Автозадача: сравни окна', 'В окне Блокнот перенеси дату в заметки']) {
    assert.equal(isPCRequest(line), true, line);
  }
  for (const line of ['на компьютере пропал звук', 'В окне Блокнот: не найди слово Привет',
    'В окне дома найди кота', 'введи меня в курс дела', 'Астра-парк, нажми Enter']) {
    assert.equal(isPCRequest(line), false, line);
  }
});

test('Свои мышь и клавиатура Астры включены для одной задачи. Системный ввод требует выбора',
  { skip: !existsSync(edge) }, async t => {
  const page = await openEdgeStable(t, installWith({}), shotsDir);
  await page.setViewport(1280, 800);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');
  await page.evaluate('document.querySelector("#chat-input-text").value = "В окне Блокнот напечатай Привет"');
  await page.click('#btn-send-chat');
  const id = await page.evaluate('window.__pcTest.wsSent.find(m => m.type === "chat.send").id');
  const review = async (token, data) => {
    const message = { id, token, type: 'pc.review', preview: false, inputChoice: true,
      windows: ['notepad.exe — Черновик'], description: 'Напечатать «Привет»', ...data };
    await page.evaluate('window.__pcTest.receive(' + JSON.stringify(message) + ')');
    await until(() => page.evaluate('document.querySelector("#pc-review").open'), 'review');
    await wait(360);
  };
  const checked = () => page.evaluate('document.querySelector("#pc-independent").checked');
  const confirm = async () => {
    await page.evaluate('document.querySelector("#pc-allow").focus()');
    await sendKey(page, 'Enter', 'Enter', 13);
  };
  await review('31'.repeat(16), {});
  assert.equal(await checked(), true);
  assert.match(await page.evaluate('document.querySelector("#pc-rule").textContent'), /Фоновый ввод/);
  await saveShot(page, 'pc12-independent');
  await confirm();
  await until(() => page.evaluate('window.__pcTest.pcResolveCalls.length === 1'), 'local choice');
  assert.deepEqual(await page.evaluate('window.__pcTest.pcResolveCalls[0]'),
    {token: '31'.repeat(16), index: 0, independent: true});
  await review('32'.repeat(16), {requiresSystemInput: true, description: 'Нажать CTRL+F'});
  assert.equal(await page.evaluate('document.querySelector("#pc-allow").disabled'), true);
  await page.click('#pc-independent');
  assert.equal(await checked(), false);
  assert.match(await page.evaluate('document.querySelector("#pc-input-hint").textContent'), /системным курсором/);
  await confirm();
  await until(() => page.evaluate('window.__pcTest.pcResolveCalls.length === 2'), 'foreground choice');
  assert.equal(await page.evaluate('window.__pcTest.pcResolveCalls[1].independent'), false);
  await review('33'.repeat(16), {cloud: 'Сервис получит кадры выбранных окон.',
    automation: {additional: ['msedge.exe — Расписание'], steps: 50, seconds: 600, maxWindows: 8}});
  assert.equal(await checked(), true);
  await page.click('#pc-window-list input');
  await page.setViewport(819, 512, 1.25);
  await page.evaluate('document.querySelector(".pc-body").scrollTop = 10000');
  await until(() => page.evaluate('!document.querySelector("#pc-allow").disabled'), 'scroll guard');
  await saveShot(page, 'pc12-auto-compact');
  const layout = await checkLayout(page, 'pc12-compact', ['#pc-review button', '#pc-window']);
  assert.deepEqual(layout.clipped, []);
  await confirm();
  await until(() => page.evaluate('window.__pcTest.taskGrants.length === 1'), 'auto choice');
  assert.deepEqual(await page.evaluate('window.__pcTest.taskGrants[0]'),
    {token: '33'.repeat(16), indices: [0, 1], independent: true});
  await review('34'.repeat(16), {inputChoice: false, independent: true});
  assert.equal(await page.evaluate('document.querySelector("#pc-input-choice").hidden'), true);
  assert.match(await page.evaluate('document.querySelector("#pc-rule").textContent'), /Фоновый ввод/);
  await page.click('#pc-deny');
  assert.equal(await page.evaluate('JSON.stringify(localStorage).includes("independent")'), false);
});

test('Один запуск для выбранных окон. Переключение режима, очистка разрешения, Esc вне диалога',
  { skip: !existsSync(edge) }, async t => {
  const page = await openEdgeStable(t, installWith({}), shotsDir);
  await page.setViewport(1280, 800);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');
  await page.evaluate('document.querySelector("#chat-input-text").value = "ПК, задача: Перенеси дату из расписания в Блокнот"');
  await page.click('#btn-send-chat');
  const id = await page.evaluate('window.__pcTest.wsSent.find(m => m.type === "chat.send").id');
  const token = '74'.repeat(16);
  const message = { id, token, type: 'pc.review', preview: false, windows: ['msedge.exe — Расписание'],
    automation: { additional: ['notepad.exe — Черновик', 'notes.exe — План на неделю',
      'example.exe — <img src=x onerror="window.__xss=true">'], steps: 50, seconds: 600, maxWindows: 2 },
    cloud: 'Сервис Gemini получит запрос, снимки выбранного окна и выполненные шаги только для этой задачи.',
    description: 'Перенеси дату из расписания в Блокнот' };
  await page.evaluate('window.__pcTest.receive(' + JSON.stringify(message) + ')');
  await until(() => page.evaluate('document.querySelector("#pc-review").open'), 'task review');
  assert.equal(await page.evaluate('document.querySelector("#pc-auto").checked'), true);
  assert.equal(await page.evaluate('document.querySelector("#pc-window-list img")'), null);
  assert.equal(await page.evaluate('document.querySelectorAll("#pc-window-list input:checked").length'), 0);
  await page.click('#pc-window-list input[value="1"]');
  assert.equal(await page.evaluate('document.querySelectorAll("#pc-window-list input:disabled").length'), 2);
  await page.click('#pc-guided');
  assert.equal(await page.evaluate('document.querySelector("#pc-others").hidden'), true);
  await page.click('#pc-auto');
  assert.equal(await page.evaluate('document.querySelectorAll("#pc-window-list input:checked").length'), 0);
  await page.click('#pc-window-list input[value="1"]');
  await wait(350);
  await saveShot(page, 'pc09-auto-windows');
  assert.equal(await page.evaluate('document.querySelector("#pc-allow").disabled'), false);
  await page.click('#pc-allow');
  assert.deepEqual(await page.evaluate('window.__pcTest.taskGrants'), []);
  await page.setViewport(819, 512, 1.25);
  await page.evaluate('document.querySelector(".pc-body").scrollTop = 10000');
  await until(() => page.evaluate('!document.querySelector("#pc-allow").disabled'), 'checked notice');
  await saveShot(page, 'pc09-auto-compact');
  const layout = await checkLayout(page, 'pc09-auto-compact', ['#pc-review button', '#pc-window']);
  assert.deepEqual(layout.clipped, []);
  await page.evaluate('document.getElementById("pc-allow").focus()');
  await sendKey(page, 'Enter', 'Enter', 13);
  await until(() => page.evaluate('window.__pcTest.taskGrants.length === 1'), 'trusted Enter');
  assert.deepEqual(await page.evaluate('window.__pcTest.taskGrants'), [{ token, indices: [0, 1] }]);
  assert.deepEqual(await page.evaluate('window.__pcTest.pcResolveCalls'), []);
  assert.equal(await page.evaluate('document.querySelector("#pc-window-list").childElementCount'), 0);
  assert.equal(await page.evaluate('JSON.stringify(localStorage).includes("Черновик")'), false);
  await sendKey(page, 'Escape', 'Escape', 27);
  await until(() => page.evaluate('window.__pcTest.pcStopCalls > 0'), 'Esc stops auto task');
  assert.equal(await page.evaluate('window.__pcTest.wsSent.some(m => m.type === "turn.cancel")'), true);
});

test('Первое окно выбирается явно. Смена окна сбрасывает отметки, а пошаговый режим выдаёт доступ к одному окну',
  { skip: !existsSync(edge) }, async t => {
  const page = await openEdgeStable(t, installWith({}), shotsDir);
  await page.setViewport(1280, 800);
  await page.navigate('dashboard/dashboard.html');
  await until(() => page.evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ws ready');
  await page.click('#home-shortcuts [data-visual-pc]');
  assert.equal(await page.evaluate('document.querySelector("#chat-input-text").value'), 'ПК, задача: ');
  const description = 'Перенеси заголовок статьи из браузера в Блокнот и проверь результат';
  await page.evaluate('document.querySelector("#chat-input-text").value += ' + JSON.stringify(description));
  await page.click('#btn-send-chat');
  const id = await page.evaluate('window.__pcTest.wsSent.find(m => m.type === "chat.send").id');
  const token = '82'.repeat(16);
  const message = { id, token, type: 'pc.review', preview: false, description,
    windows: ['notepad.exe — Черновик', 'msedge.exe — Путеводитель по Карелии', 'explorer.exe — Документы'],
    automation: { additional: [], steps: 50, guidedSteps: 5, seconds: 600, maxWindows: 8 },
    cloud: 'Сервис DeepSeek (deepseek-flash) получит запрос, снимки выбранного окна и выполненные шаги только для этой задачи.' };
  await page.evaluate('window.__pcTest.receive(' + JSON.stringify(message) + ')');
  await until(() => page.evaluate('document.querySelector("#pc-review").open'), 'task review');
  assert.equal(await page.evaluate('document.querySelector("#pc-allow").disabled'), true);
  assert.equal(await page.evaluate('document.querySelector("#pc-others").hidden'), true);
  const select = index => page.evaluate('document.querySelector("#pc-window").value = "' + index +
    '"; document.querySelector("#pc-window").dispatchEvent(new Event("change")); true');
  await select(0);
  await page.click('#pc-window-list input[value="2"]');
  await select(1);
  assert.equal(await page.evaluate('document.querySelectorAll("#pc-window-list input:checked").length'), 0);
  await page.click('#pc-window-list input[value="0"]');
  await wait(340);
  await saveShot(page, 'astra-pc09-start');
  await page.click('#pc-guided');
  assert.equal(await page.evaluate('document.querySelector("#pc-others").hidden'), true);
  assert.equal(await page.evaluate('document.querySelector("#pc-window-list").childElementCount'), 0);
  await page.evaluate('document.getElementById("pc-allow").focus()');
  await sendKey(page, 'Enter', 'Enter', 13);
  await until(() => page.evaluate('window.__pcTest.pcResolveCalls.length === 1'), 'guided allow');
  assert.deepEqual(await page.evaluate('window.__pcTest.pcResolveCalls[0]'), { token, index: 1 });
  assert.deepEqual(await page.evaluate('window.__pcTest.taskGrants'), []);
});

test('WebView2 (pywebview): живая проверка PC UI, масштабирования Windows 125% и горячей клавиши Esc', {
  todo: 'Не выполнялось: стенд запускает изолированный headless Edge, не WebView2/pywebview и не Windows-окна',
}, () => {
  assert.fail('Требуется ручная/интеграционная приёмка Astra в WebView2');
});
