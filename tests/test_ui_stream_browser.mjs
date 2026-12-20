import assert from 'node:assert/strict';
import { edge, startBrowser } from './dashboard_edge.mjs';
import { once } from 'node:events';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { extname, join, relative } from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const ui = fileURLToPath(new URL('../ui/', import.meta.url));
const hasWhite = existsSync(join(ui, 'avatar/assets/models/White_Haired_Girl.vrm'));
const mime = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml' };

async function until(read, label, timeout = 12000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const result = await read();
    if (result) return result;
    await wait(45);
  }
  throw new Error(`Timed out waiting for ${label}`);
}

function installFixture(hasWhite) {
  const fixture = window.fixture = { sockets: [], calls: [], hidden: false, config: 0, running: false, clickThrough: false };
  window.pywebview = { api: {} };
  const defaultSettings = { theme: 'obsidian', mode: 'chat', voice: 'xenia' };
  const mockProfile = {
    name: 'Саша', city: 'Ташкент', persona: '', provider: 'deepseek', model: 'deepseek-chat',
    volume: 100, microphone: '', memory: true, web: false, auto_city: false,
    offline: false, native: false, keys: {}, mcp_url: '', mcp_tools: '', folder: '',
  };
  const defaultCommands = [
    { phrase: 'Поздоровайся', action: 'say', target: 'Привет, я Астра!', enabled: true },
    { phrase: 'Запусти Dota', action: 'steam', target: '570', enabled: false },
  ];
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => fixture.hidden });

  window.WebSocket = class extends EventTarget {
    static OPEN = 1;
    constructor() {
      super();
      this.sent = [];
      fixture.sockets.push(this);
    }
    open() {
      this.readyState = 1;
      this.dispatchEvent(new Event('open'));
    }
    send(text) { this.sent.push(JSON.parse(text)); }
    close() {
      this.readyState = 3;
      this.dispatchEvent(new Event('close'));
    }
    receive(data) {
      const payload = data instanceof ArrayBuffer ? data : JSON.stringify({ v: 1, ...data });
      this.dispatchEvent(new MessageEvent('message', { data: payload }));
    }
  };

  document.addEventListener('DOMContentLoaded', () => setTimeout(() => {
    window.pywebview.api = {
      get_avatar: async () => hasWhite ? {kind:'3d', model:'white-haired-girl', custom:true}
        : {kind:'2.5d', model:'kujira', custom:false},
      get_ws_config: async () => ({ url: 'ws://127.0.0.1:23000/v1', token: `mock-${++fixture.config}` }),
      get_profile: async () => mockProfile,
      get_microphones: async () => ['Микрофон (тест)'],
      get_weather: async () => {
        fixture.calls.push(['weather']);
        return { city: mockProfile.city, temperature: 21, description: 'Ясно' };
      },
      get_commands: async () => JSON.parse(sessionStorage.getItem('mock-commands')) || defaultCommands,
      save_commands: async (commands) => {
        fixture.calls.push(['commands', commands]);
        sessionStorage.setItem('mock-commands', JSON.stringify(commands));
        return { ok: true };
      },
      open_source: async (url) => { fixture.calls.push(['source', url]); return { ok: true }; },
      open_search_once: async (token) => { fixture.calls.push(['search', token]); return true; },
      new_conversation: async (turns, id) => { fixture.history = turns; fixture.chat = id; return true; },
      delete_conversation: async id => { fixture.deleted = id; return true; },
      memory_records: async (scope) => ({records: scope === 'user' && !fixture.forgot ?
        [{id: 7, text: '<b>Важно</b>'}] : [], more: false}),
      forget_record: async (...args) => { fixture.forgot = args; return {ok: true}; },
      get_voice_access: async () => fixture.access ??= {offline:location.search === '?offline',fish:{saved:false,enabled:false},elevenlabs:{saved:false,enabled:false}},
      set_voice_access: async (service, enabled, key, forget) => {
        fixture.access[service] = {enabled, saved: !forget && Boolean(key || fixture.access[service].saved)};
        const saved = JSON.parse(sessionStorage.getItem('mock-settings'));
        if (!enabled && saved?.voice.startsWith(service + ':')) {
          sessionStorage.setItem('mock-settings', JSON.stringify({...saved, voice:'xenia'}));
        }
        return fixture.access;
      },
      search_fish_voices: async (title,page,mine) => {
        fixture.calls.push(['catalog', title, page, mine]);
        if (page === 2) await new Promise(resolve => { fixture.releasePage = resolve; });
        return {items: [{id: 'b'.repeat(32), title:'<b>Ирина</b>', author:'Тест'}], page, more:page === 1};
      },
      get_settings: async () => JSON.parse(sessionStorage.getItem('mock-settings')) || defaultSettings,
      save_settings: async (settings) => {
        fixture.calls.push(['save', settings]);
        if (fixture.failSave) throw new Error('Ошибка записи');
        sessionStorage.setItem('mock-settings', JSON.stringify(settings));
        return settings;
      },
      get_offline_stt_state: async () => ({ running: fixture.running, error: fixture.captureError || '' }),
      toggle_offline_stt: async (running) => {
        fixture.calls.push(['stt', running]);
        if (fixture.failCapture) {
          fixture.captureError = 'Устройство занято';
          return false;
        }
        fixture.captureError = '';
        fixture.running = running;
        return true;
      },
      speak_text: async (_, voice) => {
        fixture.calls.push(['speak', voice]);
        const id = `preview-${voice}`;
        if (fixture.earlyWarning) fixture.sockets.at(-1).receive({ type: 'warning', id, message: 'Сбой голоса' });
        fixture.sockets.at(-1).receive({ type: 'voice.done', id, text: 'Проверка', cancelled: false });
        return { queued: true, id };
      },
      get_click_through: async () => fixture.clickThrough,
      toggle_click_through: async (value) => (fixture.clickThrough = value),
    };
    window.dispatchEvent(new Event('pywebviewready'));
  }, 0));
}

test('dashboard, FlowEditor and VRM overlay in isolated Edge at both desktop sizes', { skip: !existsSync(edge), timeout: 60000 }, async (t) => {
  const server = createServer(async (request, response) => {
    const file = join(ui, new URL(request.url, 'http://127.0.0.1').pathname.replace(/^\/ui\//, ''));
    if (relative(ui, file).startsWith('..')) return response.writeHead(403).end();
    try {
      response.writeHead(200, { 'content-type': mime[extname(file)] || 'application/octet-stream' }).end(await readFile(file));
    } catch {
      if (response.headersSent) response.end();
      else response.writeHead(404).end();
    }
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = `http://127.0.0.1:${server.address().port}`;
  t.after(() => {
    server.closeAllConnections();
    server.close();
  });
  const profile = await mkdtemp(join(tmpdir(), 'astra-ui-stream-'));
  const { command, events } = await startBrowser(profile, t);

  async function evaluate(expression) {
    const result = await command('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result.value;
  }
  async function navigate(path) {
    await command('Page.navigate', { url: `${origin}/ui/${path}` });
    await until(() => evaluate(`location.pathname.endsWith(${JSON.stringify(path.split('?')[0])}) && document.readyState === 'complete'`).catch(() => false), path);
  }
  const click = (selector) => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const visible = (selector) => evaluate(`Boolean(document.querySelector(${JSON.stringify(selector)}).getClientRects().length)`);
  const content = (selector) => evaluate(`document.querySelector(${JSON.stringify(selector)}).textContent.trim()`);
  const receive = (message) => evaluate(`fixture.sockets.at(-1).receive(${JSON.stringify(message)})`);
  const readySocket = async (role, suffix) => {
    await until(() => evaluate('fixture.sockets.length'), 'mock socket');
    assert.deepEqual(await evaluate('fixture.sockets.at(-1).open(); fixture.sockets.at(-1).sent'), [
      { v: 1, type: 'auth', role, token: `mock-${suffix}` },
    ]);
    await receive({ type: 'ready' });
  };

  await command('Page.enable');
  await command('Network.enable');
  await command('Page.addScriptToEvaluateOnNewDocument', { source: `(${installFixture})(${hasWhite})` });
  await command('Emulation.setDeviceMetricsOverride', { width: 940, height: 620, deviceScaleFactor: 1, mobile: false });
  await navigate('dashboard/dashboard.html');
  assert.equal(await evaluate('document.querySelector("#btn-send-chat").disabled'), true);
  await readySocket('dashboard', 1);
  await until(() => evaluate('!document.querySelector("#theme-select").disabled'), 'settings');
  await until(async () => (await content('#home-greeting')) === 'Привет, Саша!', 'home profile');

  const shot = async (name) => {
    if (!process.env.ASTRA_UI_SHOTS) return;
    await wait(280);
    const {data} = await command('Page.captureScreenshot', {format:'png'});
    await writeFile(join(process.env.ASTRA_UI_SHOTS, name+'.png'), Buffer.from(data,'base64'));
  };
  for (const [width, height] of [[940, 620], [1080, 720]]) {
    await command('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false });
    for (const tab of ['home', 'desktop', 'flows', 'workshop', 'model', 'voice', 'ai', 'settings']) {
      await click(`[data-tab="${tab}"]`);
      if (['home', 'voice', 'desktop', 'flows', 'settings'].includes(tab)) await shot(tab + width);
      if (tab === 'voice') {
        await click('[data-voice-source="fish"]');
        assert.equal(await evaluate('document.querySelectorAll("#voice-grid .voice-card").length'), 9);
        await shot('fish' + width);
        await click('[data-voice-source="local"]');
      }
      assert.equal(await visible(`#tab-${tab}`), true);
      assert.equal(await evaluate('document.querySelector(".main-viewport").scrollWidth <= innerWidth'), true);
    }
  }
  assert.equal(await evaluate('document.getAnimations().filter(a => a.playState === "running" && a.effect.getTiming().iterations === Infinity).length'), 0);
  await click('[data-tab="ai"]');
  await click('[data-settings-target="pf-ai"]');
  await until(() => evaluate('document.activeElement.id === "pf-ai"'), 'provider settings link');
  await evaluate('document.querySelector("#pf-records").open = true');
  await until(() => evaluate('document.querySelector("#pf-record-list span")?.textContent === "<b>Важно</b>"'), 'memory record');
  assert.equal(await evaluate('document.querySelector("#pf-record-list b")'), null);
  await click('#pf-record-list button');
  assert.equal(await content('#pf-record-list button'), 'Удалить?');
  await click('#pf-record-list button');
  await until(() => evaluate('!document.querySelector("#pf-record-list button")'), 'record removed');
  assert.deepEqual(await evaluate('fixture.forgot'), ['user', 7, '<b>Важно</b>']);
  await click('[data-tab="voice"]');
  await click('[data-settings-target="pf-microphone"]');
  await until(() => evaluate('document.activeElement.id === "pf-microphone"'), 'microphone settings link');

  await click('[data-tab="home"]');
  await click('#chat-details-toggle');
  assert.equal(await visible('#agent-status'), true);
  await click('#chat-details-toggle');
  assert.equal(await visible('#agent-status'), false);
  await click('#composer-tools-toggle');
  await click('#composer-tools [data-prompt="найди файл "]');
  assert.equal(await evaluate('document.querySelector("#chat-input-text").value'), 'найди файл ');
  await click('[data-tab="home"]');
  await click('#home-weather-trigger');
  await until(async () => (await content('#weather-temperature')) === '+21°', 'weather data');
  assert.equal(await content('#weather-city'), 'Ташкент');
  assert.equal(await content('#weather-description'), 'Ясно');
  await click('#desktop-arrange');
  await click('[data-widget="tasks"] .widget-order button');
  assert.equal(await evaluate('document.querySelector("#desktop-widgets").firstElementChild.dataset.widget'), 'tasks');
  assert.equal(await evaluate(`(() => {
    const dataTransfer = new DataTransfer();
    const system = document.querySelector('[data-widget="system"]');
    const notes = document.querySelector('[data-widget="notes"]');
    system.dispatchEvent(new DragEvent('dragstart', {bubbles:true,dataTransfer}));
    notes.dispatchEvent(new DragEvent('drop', {bubbles:true,cancelable:true,dataTransfer}));
    return notes.previousElementSibling === system;
  })()`), true);
  await click('#desktop-arrange');
  await evaluate(`document.querySelector('#new-task-input').value = 'Проверить проект'; document.querySelector('#task-add-form').requestSubmit();`);
  await click('#btn-add-event');
  await evaluate(`document.querySelector('#calendar-title').value = 'Ревью дизайна'; document.querySelector('#calendar-time').value = '14:00'; document.querySelector('#calendar-form').requestSubmit();`);
  await evaluate(`const notes = document.querySelector('#sticky-note-content'); notes.value = 'Кофе, молоко, тёмный шоколад.'; notes.dispatchEvent(new Event('input'));`);
  await receive({ type: 'telemetry', cpu: 24, ram: 61, gpu: 12 });
  await shot('desktop-data1080');

  await click('[data-tab="flows"]');
  await until(() => evaluate('document.querySelectorAll("#command-list li").length === 2'), 'commands loaded');
  await click('#command-new');
  await evaluate(`document.querySelector('#command-phrase').value = 'Привет тест';
    const action = document.querySelector('#command-action'); action.value = 'say'; action.dispatchEvent(new Event('change'));
    document.querySelector('#command-target').value = 'Готово'; document.querySelector('#command-form').requestSubmit();`);
  await until(() => evaluate('document.querySelectorAll("#command-list li").length === 3'), 'command added');
  assert.deepEqual(await evaluate('fixture.calls.findLast(call => call[0] === "commands")[1].at(-1)'), { phrase: 'Привет тест', action: 'say', target: 'Готово', enabled: true });
  await evaluate(`document.querySelector('#command-enabled').checked = false; document.querySelector('#command-form').requestSubmit();`);
  await until(() => evaluate('fixture.calls.findLast(call => call[0] === "commands")[1].at(-1).enabled === false'), 'command switch');
  await evaluate(`const search = document.querySelector('#command-search'); search.value = 'тест'; search.dispatchEvent(new Event('input'));`);
  assert.equal(await evaluate('document.querySelectorAll("#command-list li").length'), 1);
  await click('#command-delete');
  assert.equal(await evaluate('document.querySelector("#command-confirm").open'), true);
  await click('#command-confirm-ok');
  await until(() => evaluate('fixture.calls.findLast(call => call[0] === "commands")[1].length === 2'), 'command deleted');
  await evaluate(`document.querySelector('#command-search').value = ''; document.querySelector('#command-search').dispatchEvent(new Event('input'));`);
  await until(async () => (await content('#model-preview-status')).includes(hasWhite ? 'White_Haired_Girl' : 'Kujira'), 'real model preview');
  assert.equal(await evaluate('document.querySelectorAll("#avatar-poses button:not([hidden])").length'), hasWhite ? 6 : 8);
  assert.ok(await evaluate('document.querySelector("#avatar-anchor").hidden'));
  const cleanup = await evaluate(`(async () => {
    const {VRMViewer} = await import('../avatar/vrm_viewer.js');
    const {loadModelPreview} = await import('./model_preview.mjs');
    const original = VRMViewer.prototype.loadModel;
    const getAvatar = window.pywebview.api.get_avatar;
    window.pywebview.api.get_avatar = async () => ({kind:'3d', model:'white-haired-girl', custom:true});
    let released = false, staleResize = false;
    VRMViewer.prototype.loadModel = async function () {
      this.resize = () => { staleResize = true; };
      const dispose = this.renderer.dispose.bind(this.renderer);
      this.renderer.dispose = () => { dispose(); released = true; };
      throw new Error('test-asset-unavailable');
    };
    try {
      await loadModelPreview(document.createElement('canvas'), document.createElement('p'), []);
    } catch (e) {
      window.dispatchEvent(new Event('resize'));
      if (e.message !== 'test-asset-unavailable') throw e;
      return released && !staleResize;
    } finally {
      VRMViewer.prototype.loadModel = original;
      window.pywebview.api.get_avatar = getAvatar;
    }
  })()`);
  assert.equal(cleanup, true);

  await evaluate(`fixture.failSave = true; document.querySelector('#theme-select').value = 'pearl';
    document.querySelector('#theme-select').dispatchEvent(new Event('change')); document.querySelector('#save-settings').click()`);
  await until(async () => (await content('#settings-feedback')) === 'Ошибка записи', 'settings failure');
  await evaluate(`fixture.failSave = false; document.querySelector('#ai-mode').value = 'code';
    document.querySelector('#voice-select').value = 'eugene'; document.querySelector('#save-settings').click()`);
  await until(async () => (await content('#settings-feedback')) === 'Настройки сохранены', 'settings saved');
  assert.deepEqual(await evaluate('fixture.calls.at(-1)'), ['save', { theme: 'pearl', mode: 'code', voice: 'eugene' }]);

  await click('[data-tab="voice"]');
  await evaluate('fixture.failCapture = true');
  await click('#stt-toggle');
  await until(async () => (await content('#voice-stt-feedback')) === 'Устройство занято', 'STT error');
  await evaluate('fixture.failCapture = false');
  await click('#stt-toggle');
  await until(() => evaluate('document.querySelector("#stt-toggle").getAttribute("aria-pressed") === "true"'), 'STT enabled');
  assert.equal(await evaluate('document.querySelector("#btn-speech-trigger").getAttribute("aria-pressed")'), 'true');

  for (const voice of ['xenia', 'baya', 'kseniya', 'aidar', 'eugene']) {
    await evaluate(`document.querySelector('#voice-select').value = '${voice}'; document.querySelector('#btn-test-tts-speak').click()`);
    await until(async () => (await content('#voice-preview-status')) === 'Проверка озвучки завершена', 'voice.done');
    assert.deepEqual(await evaluate('fixture.calls.at(-1)'), ['speak', voice]);
  }
  assert.equal(await evaluate('document.querySelector("option[value=ru-RU-SvetlanaNeural]").parentElement.disabled'), true);
  const chatBefore = await content('#chat-feedback');
  await receive({type:'warning', id:'preview-eugene', message:'Позднее предупреждение'});
  assert.equal(await content('#voice-preview-status'), 'Позднее предупреждение');
  assert.equal(await content('#chat-feedback'), chatBefore);
  await evaluate('fixture.earlyWarning = true');
  await click('#btn-test-tts-speak');
  await until(async () => (await content('#voice-preview-status')) === 'Сбой голоса', 'early warning');
  assert.equal(await content('#chat-feedback'), chatBefore);
  await evaluate('fixture.earlyWarning = false');
  await click('[data-voice-source="fish"]');
  await click('.voice-card');
  assert.equal(await visible('#voice-dialog'), true);
  assert.equal(await evaluate('document.querySelector("#voice-enabled").checked'), false);
  await evaluate('document.querySelector("#voice-key").value="dummy-fixture"');
  await click('#voice-enabled');
  await click('#access-save');
  await until(async () => !await visible('#voice-dialog'), 'key dialog closed');
  assert.equal(await evaluate('document.querySelector("#voice-key").value'), '');
  await click('.voice-card');
  await click('#btn-test-tts-speak');
  await until(() => evaluate('fixture.calls.at(-1)[1]==="fish:1517957baadd4526a52dab051ba6693b"'), 'Fish preview');
  await click('#voice-save');
  await until(() => evaluate('fixture.calls.at(-1)[0]==="save"'), 'Fish save');
  assert.equal(await evaluate('JSON.parse(sessionStorage.getItem("mock-settings")).voice'), 'fish:1517957baadd4526a52dab051ba6693b');
  assert.equal(await evaluate('JSON.stringify(sessionStorage).includes("dummy-fixture")'), false);
  await click('#fish-mine');
  await click('#fish-search button');
  await until(() => visible('#fish-pager'), 'catalog');
  assert.deepEqual(await evaluate('fixture.calls.at(-1)'), ['catalog','',1,true]);
  assert.equal(await content('.voice-card strong'), '<b>Ирина</b>');
  assert.equal(await evaluate('document.querySelectorAll(".voice-card b").length'), 0);
  await click('#fish-next');
  await click('#fish-next');
  assert.deepEqual(await evaluate('fixture.calls.at(-1)'), ['catalog','',2,true]);
  assert.equal(await evaluate('fixture.calls.filter(c => c[0] === "catalog" && c[2] === 2).length'), 1);
  await evaluate('fixture.releasePage()');
  await until(async () => (await content('#fish-page')) === '2', 'page 2');
  await click('#voice-keys');
  await click('#voice-forget');
  await until(() => evaluate('document.querySelector("#voice-select").value === "xenia"'), 'local after key removal');
  assert.equal(await evaluate('document.querySelector("#voice-save").disabled'), true);
  await click('[data-voice-source="elevenlabs"]');
  await click('#voice-keys');
  await evaluate('document.querySelector("#voice-key").value="sample-eleven"');
  await click('#voice-enabled');
  await click('#access-save');
  await evaluate('document.querySelector("#manual-voice-id").value="testElevenVoice"');
  await click('#manual-voice button');
  await click('#btn-test-tts-speak');
  await until(() => evaluate('fixture.calls.at(-1)[1]==="elevenlabs:testElevenVoice"'), 'ElevenLabs preview');
  await click('[data-voice-source="local"]');
  await click('[data-voice="eugene"]');
  await click('#voice-save');
  await until(() => evaluate('JSON.parse(sessionStorage.getItem("mock-settings")).voice === "eugene"'), 'local restored');
  await click('[data-tab="home"]');
  assert.equal(await evaluate('document.querySelectorAll(".chat-msg").length'), 0);
  const packet = await evaluate(`document.querySelector('#chat-input-text').value = 'Привет';
    document.querySelector('#chat-form').requestSubmit(); fixture.sockets[0].sent.at(-1)`);
  assert.match(packet.id, /^[0-9a-f-]{36}$/);
  assert.equal(packet.mode, 'code');
  await evaluate(`for (const text of ['<b>', 'Пер', 'вая']) fixture.sockets.at(-1).receive({
    type:'chat.delta', id:${JSON.stringify(packet.id)}, text
  });`);
  await until(async () => await content('.chat-msg-astra .chat-bubble-text') === '<b>Первая', 'batched chat deltas');
  await receive({ type: 'warning', id: packet.id, message: 'Озвучка недоступна' });
  await click('#btn-stop-chat');
  assert.deepEqual(await evaluate('fixture.sockets[0].sent.at(-1)'), { v: 1, type: 'turn.cancel', id: packet.id });
  await receive({ type: 'chat.done', id: packet.id, text: '<b>Первая часть', cancelled: true });
  assert.equal(await content('.chat-msg-astra .chat-bubble-text'), '<b>Первая часть');
  assert.equal(await content('.chat-msg-astra .chat-turn-state'), 'Ответ остановлен');
  await receive({ type: 'chat.sources', id: packet.id, items: [
    { title: '<b>Источник</b>', url: 'https://example.invalid/reference', snippet: 'Тестовый результат' },
    { title: 'Неверная схема', url: 'javascript:0', snippet: '' },
  ] });
  await until(() => evaluate('document.querySelector(".source-link")?.textContent === "<b>Источник</b>"'), 'source shown as plain text');
  assert.equal(await evaluate('document.querySelectorAll(".source-link").length'), 1);
  await click('.source-link');
  assert.deepEqual(await evaluate('fixture.calls.at(-1)'), ['source', 'https://example.invalid/reference']);
  await receive({ type: 'mic.state', message: 'Слушаю', running: true });
  await receive({ type: 'mic.level', level: .625, speech: true });
  await until(async () => (await content('#chat-mic-label')) === 'Слышу вас', 'chat microphone level');
  assert.equal(await evaluate('document.querySelector("#chat-mic-readout").style.getPropertyValue("--mic-level")'), '0.625');
  await shot('chat-pearl1080');
  await receive({ type: 'chat.user', id: 'speech_1', text: 'Голосовое сообщение' });
  await receive({ type: 'error', id: 'speech_1', message: 'Ошибка модели' });
  assert.equal(await content('#chat-feedback'), 'Ошибка модели');
  await click('#btn-new-chat');
  assert.equal(await visible('#chat-empty'), true);
  await click('#btn-last-chat');
  assert.equal(await content('.chat-msg-user .chat-bubble-text'), 'Привет');
  assert.deepEqual(await evaluate('fixture.history'), [], 'cancelled and failed turns stay out of model context');
  await receive({ type: 'chat.user', id: 'remember_1', text: 'Мой голосовой вопрос' });
  await receive({ type: 'chat.done', id: 'remember_1', text: 'Завершённый ответ', memory_scope: 'user', cancelled: false });
  await receive({ type: 'chat.user', id: 'private_1', text: 'Покажи файл' });
  await receive({ type: 'chat.done', id: 'private_1', text: 'Личный путь', cancelled: false });
  const originalChat = await evaluate('document.querySelector("[data-thread-id][aria-current]").dataset.threadId');
  assert.equal(await evaluate('fixture.chat'), originalChat);
  await click('#btn-new-chat');
  await evaluate('document.querySelector("#chat-input-text").value = "Байкал"');
  await click('#chat-web-search');
  assert.equal(await evaluate('document.querySelector("#chat-input-text").value'), 'найди в интернете Байкал');
  await click('#chat-web-search');
  assert.equal(await evaluate('document.querySelector("#chat-input-text").value'), 'Байкал');
  await click('#composer-tools-toggle');
  await click('#composer-tools [data-prompt="найди в истории "]');
  assert.equal(await evaluate('document.querySelector("#chat-input-text").value'), 'найди в истории Байкал');
  await evaluate('document.querySelector("#chat-input-text").value = ""');
  await click('#composer-tools-toggle');
  await click('#composer-tools [data-prompt="найди в интернете "]');
  const webPacket = await evaluate(`const input = document.querySelector('#chat-input-text'); input.value += 'что посмотреть в Казани за выходные?';
    document.querySelector('#chat-form').requestSubmit(); fixture.sockets[0].sent.at(-1)`);
  assert.equal(webPacket.text, 'найди в интернете что посмотреть в Казани за выходные?');
  await receive({ type: 'chat.sources', id: webPacket.id, items: [{ title: 'Казанский кремль', url: 'https://example.invalid/kazan' }] });
  await receive({ type: 'chat.done', id: webPacket.id, text: 'Я бы разделила прогулку на два дня.\n\nВ субботу начните с Кремля и набережной. Во второй половине дня зайдите в центр семьи «Казан».\n\nВ воскресенье пройдите по Старо-Татарской слободе и загляните в музей чак-чака.', cancelled: false });
  assert.equal(await evaluate('document.querySelectorAll("[data-thread-id]").length'), 2);
  const webChat = await evaluate('document.querySelector("[data-thread-id][aria-current]").dataset.threadId');
  const filterChats = (term) => evaluate(`{
    const filter = document.querySelector('#chat-search');
    filter.value = ${JSON.stringify(term)};
    filter.dispatchEvent(new Event('input'));
    Array.from(document.querySelectorAll('[data-thread-id]'), item => item.dataset.threadId);
  }`);
  assert.deepEqual(await filterChats('ГОЛОСОВОЙ вопрос'), [originalChat]);
  assert.deepEqual(await filterChats('завершенный ответ'), [originalChat]);
  await click('[data-thread-id]');
  assert.equal(await evaluate('fixture.chat'), originalChat);
  assert.ok(await evaluate('document.querySelectorAll(".chat-bubble-text").length > 1'));
  assert.deepEqual(await filterChats('Казани'), [webChat]);
  assert.deepEqual(await filterChats('нет совпадения'), []);
  assert.equal(await content('#chat-threads-empty'), 'Ничего не найдено.');
  assert.equal((await filterChats('')).length, 2);
  await click(`[data-thread-id="${originalChat}"]`);
  assert.equal(await content('.chat-msg-user .chat-bubble-text'), 'Привет');
  const restored = [{ scope: 'user', question: 'Мой голосовой вопрос', answer: 'Завершённый ответ' }];
  assert.deepEqual(await evaluate('fixture.history'), restored);
  await click(`[data-thread-id="${webChat}"]`);
  assert.deepEqual(await evaluate('fixture.history'), []);
  assert.match(await content('.chat-msg-astra .chat-bubble-text'), /два дня/);
  assert.equal(await content('.source-link'), 'Казанский кремль');
  assert.match(await content('#current-chat-title'), /^Что посмотреть/);
  if (process.env.ASTRA_UI_SHOTS) {
    await evaluate(`{
      const theme = document.querySelector('#theme-select'); theme.value = 'obsidian'; theme.dispatchEvent(new Event('change'));
      const mode = document.querySelector('#ai-mode'); mode.value = 'chat'; mode.dispatchEvent(new Event('change'));
    }`);
    await shot('chat-obsidian1080');
    await click('#chat-details-toggle');
    await shot('chat-aside1080');
    await click('#chat-details-toggle');
    await evaluate(`{
      const theme = document.querySelector('#theme-select'); theme.value = 'pearl'; theme.dispatchEvent(new Event('change'));
      const mode = document.querySelector('#ai-mode'); mode.value = 'code'; mode.dispatchEvent(new Event('change'));
    }`);
  }
  await click('#btn-clear-chat');
  assert.equal(await evaluate('fixture.deleted'), webChat);
  assert.equal(await visible('#chat-empty'), true);
  assert.equal(await evaluate('document.querySelectorAll("[data-thread-id]").length'), 1);
  await receive({ type: 'chat.user', id: 'search_1', text: 'Найди информацию о Байкале' });
  const ticket = 'f'.repeat(32);
  await receive({ type: 'chat.done', id: 'search_1', text: 'Поиск выключен.', cancelled: false,
    search_offer: { query: '<b>Байкал</b>', token: ticket } });
  assert.equal(await content('.search-once'), 'Открыть в Google · <b>Байкал</b>');
  assert.equal(await evaluate('document.querySelectorAll(".search-once b").length'), 0);
  assert.equal(await evaluate('JSON.stringify(localStorage).includes("f".repeat(32))'), false);
  await click('.search-once');
  assert.deepEqual(await evaluate('fixture.calls.at(-1)'), ['search', ticket]);
  assert.equal(await evaluate('document.querySelector(".search-once")'), null);
  await click('#btn-clear-chat');
  await click('[data-tab="desktop"]');
  await receive({ type: 'telemetry', cpu: 12, ram: 61, gpu: 15 });
  assert.equal(await content('#gpu-val-text'), '15%');
  await click('[data-tab="voice"]');
  await receive({ type: 'telemetry', cpu: 15, ram: 50, gpu: 27 });
  await receive({ type: 'telemetry', cpu: 15, ram: 50, gpu: 28 });
  assert.equal(await content('#gpu-val-text'), '15%');
  await click('[data-tab="desktop"]');
  assert.equal(await content('#gpu-val-text'), '28%');
  await evaluate('fixture.hidden = true; document.dispatchEvent(new Event("visibilitychange"))');
  await receive({ type: 'telemetry', cpu: 15, ram: 50, gpu: 37 });
  assert.equal(await content('#gpu-val-text'), '28%');
  await evaluate('fixture.hidden = false; document.dispatchEvent(new Event("visibilitychange"))');
  assert.equal(await content('#gpu-val-text'), '37%');
  await receive({ type: 'telemetry', cpu: 12, ram: 61, gpu: null });
  assert.equal(await content('#gpu-val-text'), '—');
  await evaluate('fixture.sockets[0].close()');
  await until(() => evaluate('fixture.sockets.length === 2'), 'reconnect');
  await readySocket('dashboard', 2);
  assert.equal(await evaluate('fixture.sockets[1].sent.length'), 1);

  await navigate('dashboard/flow_editor.html?flow=flow_guard');
  assert.ok(await evaluate('document.querySelector("#nodes-layer").children.length > 0'));
  await navigate('dashboard/dashboard.html');
  await until(() => evaluate('document.documentElement.dataset.theme === "pearl"'), 'restored settings');
  await until(() => evaluate('!document.querySelector("#voice-select").disabled'), 'restored bridge settings');
  assert.equal(await evaluate('document.querySelector("#voice-select").value'), 'eugene');
  assert.deepEqual(await evaluate('fixture.history'), [], 'empty dashboard resets a running backend on reload');
  await click('#btn-last-chat');
  assert.equal(await content('.chat-msg-user .chat-bubble-text'), 'Привет');
  assert.deepEqual(await evaluate('fixture.history'), restored, 'only approved pairs survive a page reload');
  assert.equal(await evaluate('fixture.chat'), originalChat);
  await click('[data-tab="desktop"]');
  assert.equal(await evaluate('document.querySelector("#desktop-widgets").firstElementChild.dataset.widget'), 'tasks');
  assert.equal(await content('#calendar-events-list .timeline-title'), 'Ревью дизайна');
  assert.equal(await evaluate('document.querySelector("#sticky-note-content").value'), 'Кофе, молоко, тёмный шоколад.');
  await navigate('dashboard/dashboard.html?offline');
  await until(() => evaluate('location.search === "?offline" && fixture.access?.offline === true'), 'offline launch');
  await click('[data-voice-source="fish"]');
  assert.equal(await evaluate('Array.from(document.querySelectorAll("#fish-search input, #fish-search button, #voice-keys, #manual-voice input, #manual-voice button, #voice-grid button")).every(el => el.disabled)'), true);
  assert.equal(await evaluate('fixture.calls.filter(c => c[0] === "catalog").length'), 0);

  await command('Emulation.setDeviceMetricsOverride', { width: 420, height: 600, deviceScaleFactor: 2, mobile: false });
  await navigate('avatar/avatar.html');
  await readySocket('avatar', 1);
  await until(() => evaluate('window.avatar?.isReady()'), 'avatar overlay');
  assert.equal(await evaluate('avatar.getViewer().model'), hasWhite ? 'white-haired-girl' : 'kujira');
  if (hasWhite) assert.equal(await evaluate('avatar.getViewer().renderer.getPixelRatio()'), 1.25);
  else assert.equal(await evaluate('avatar.getViewer().surface.classList.contains("kujira")'), true);
  await evaluate('document.querySelector("#drag-handle").dispatchEvent(new Event("dblclick"))');
  assert.equal(await evaluate('fixture.clickThrough'), true);
  await receive({ type: 'avatar.state', x: 5000, y: -5000, fullscreen: false });
  await until(() => evaluate('avatar.getGaze().x > 0.45'), 'global gaze while click-through');

  await receive({ type: 'avatar.cue', emotion: 'happy', gesture: 'wave' });
  await until(() => evaluate('avatar.getViewer().vrm.expressionManager.getValue("happy") > 0.3'), 'emotion');
  await until(() => evaluate(hasWhite
    ? 'avatar.getViewer().vrm.humanoid.getNormalizedBoneNode("rightUpperArm").rotation.z > -0.7'
    : 'Number.isFinite(avatarController.cues.waveStartedAt)'), 'wave');
  await receive({ type: 'avatar.state', x: 1, y: 1, fullscreen: true });
  assert.equal(await visible('#app-container'), false);
  assert.equal(await evaluate('avatarController.frameId === null && avatarController.frameTimer === null'), true);
  await receive({ type: 'avatar.state', x: 1, y: 1, fullscreen: false });
  assert.equal(await visible('#app-container'), true);
  await evaluate('fixture.hidden = true; document.dispatchEvent(new Event("visibilitychange"))');
  assert.equal(await evaluate('avatarController.frameId === null && avatarController.frameTimer === null'), true);
  await evaluate('fixture.hidden = false; document.dispatchEvent(new Event("visibilitychange"))');
  assert.equal(await visible('#app-container'), true);
  const remote = events.filter(({ method, params }) => method === 'Network.requestWillBeSent' &&
    /^https?:/.test(params.request.url) && !params.request.url.startsWith(`${origin}/`));
  assert.deepEqual(remote.map(({ params }) => params.request.url), []);
});
