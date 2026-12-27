import { initLibrary } from './voice_library.mjs';
import { conversationHistory, createChatArchive, safeSources } from './home_chats.mjs';
import { initCommands } from './home_commands.mjs';
import { initWorkshop } from './home_workshop.mjs';
import { initSettingsPages, renderProfile } from './home_settings.mjs';
import { createDeskArt, decorateHome, icon, initHomeWidgets } from './home_ui.mjs';
import { initAttachments } from './chat_files.mjs';
import { initPC, initMessenger, isPCRequest, isWindowLook } from './pc_control.mjs';
let pc;
let attachments;
let library;
const playable = voice => OFFLINE_VOICES.has(voice) || Boolean(voice.includes(':') && library?.can(voice));
import { AstraWebSocket, onPywebviewReady } from '../shared/ws_client.mjs';

const MODES = { chat: 'Чат', task: 'Задачи', code: 'Код', game: 'Игра' };
const THEMES = ['obsidian', 'titan', 'ember', 'steel', 'aurora', 'pearl'];
const OFFLINE_VOICES = new Set(['auto', 'xenia', 'baya', 'kseniya', 'aidar', 'eugene']);
const CONNECTION_LABELS = {
  offline: 'Ожидание запуска приложения',
  connecting: 'Подключение…',
  reconnecting: 'Восстановление связи…',
  ready: 'Соединение установлено',
};
const TURN_ID = /^[A-Za-z0-9_-]{1,64}$/;
const CLOCK = new Intl.DateTimeFormat('ru-RU', { timeStyle: 'medium' });
const get = (id) => document.getElementById(id);

let api;
let currentTab = 'home';
let modelPreview;
let modelLoading = false;
let savedSettings;
let settingsBusy = false;
let stt = {};
let sttBusy = false;
let voicePreviewBusy = false;
let voicePreviewId;
let voicePreviewIssue = false;
const earlyVoiceEvents = [];
let clickThrough = false;
let activeTurnId = null;
let hasTelemetry = false;
let deferredTelemetry = null;
let chatFrame = null;
let micFrame = null;
let mic = { level: 0, speech: false, message: '' };
let chatArchive;
let threadSwitch = null;
let switchFailed = false;
let workbench;
let commands;
let workshop;
let settingsPages;
let deskArt;
let preferencesReady;
let chatDirty = true;
let renderedThread = null;
let followChat = true;
const chatRows = new Map();
let searchOffer = null;
const webPrompt = 'найди в интернете ';
const pendingReplies = new Set();
const turns = new Map();
const pendingPCReply = new WeakMap();
const finishedTurns = new Map();

const stream = new AstraWebSocket({
  role: 'dashboard',
  getConfig: () => api.get_ws_config(),
  onState: handleConnection,
  onMessage: handleMessage,
});

function node(tag, className, text) {
  const element = document.createElement(tag);
  element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function feedback(id, message = '', tone = '') {
  const element = get(id);
  element.textContent = message;
  element.dataset.tone = tone;
}

function errorMessage(error, fallback) {
  if (typeof error === 'string' && error.trim()) return error;
  return error?.message || fallback;
}

function toast(message) {
  const element = node('div', 'toast', message);
  get('toast-container').append(element);
  setTimeout(() => element.remove(), 3500);
}

function init() {
  decorateHome();
  pc = initPC(() => api, toast);
  attachments = initAttachments(() => api, () => {
    updateComposer();
    renderConnection();
  }, () => setComposerTools(false), toast);
  settingsPages = initSettingsPages();
  window.addEventListener('astra-profile', ({ detail }) => renderProfile(detail));
  chatArchive = createChatArchive(selectConversation, toast, deleteConversation, showSearchMatch);
  workbench = initHomeWidgets(selectTab);
  commands = initCommands();
  workshop = initWorkshop(commands.guardNavigation);
  deskArt = createDeskArt();
  deskArt.show(currentTab);
  document.addEventListener('visibilitychange', syncWorkspace);
  get('voice-save').addEventListener('click', saveSettings);
  get('ai-save').addEventListener('click', saveSettings);
  document.querySelectorAll('[data-mode]').forEach(button => {
    button.addEventListener('click', () => {
      const mode = get('ai-mode');
      mode.value = button.dataset.mode;
      mode.dispatchEvent(new Event('change'));
    });
  });
  document.querySelectorAll('[data-prompt]').forEach((button) => {
    button.addEventListener('click', () => prepareChat(button.dataset.prompt + searchDraft()));
  });
  get('chat-web-search').addEventListener('click', () => {
    const active = get('chat-input-text').value.startsWith(webPrompt);
    prepareChat((active ? '' : webPrompt) + searchDraft());
  });
  get('composer-tools-toggle').addEventListener('click', () => setComposerTools(get('composer-tools').hidden));
  get('pc-open-bar').onclick = async () => {
    setComposerTools(false);
    if (!await api?.open_avatar_pc?.()) toast('Панель Астры пока недоступна.');
  };
  get('pc-live-mode').onchange = async event => {
    if (!await api?.set_pc_mode?.(event.target.value)) toast('Не удалось изменить режим управления.');
    await refreshPCMode();
    updateComposer();
  };
  get('pc-forget-model').onclick = async () => {
    if (await api?.forget_pc_model?.()) toast('Для следующей задачи Астра снова попросит разрешение.');
    await refreshPCMode();
  };
  get('chat-pc-help').addEventListener('click', () => prepareChat('Покажи команды ПК'));
  initMessenger({
    getAnswer: () => chatArchive.active?.messages.findLast(m =>
      m.sender === 'astra' && !m.localPreview && m.text?.trim())?.text || '',
    prepare: prepareChat,
    canOpen: () => {
      if (attachments.files.length || activeTurnId) {
        toast(attachments.files.length ? 'Уберите вложения перед управлением ПК.' : 'Сначала завершите текущую задачу.');
        return false;
      }
      setComposerTools(false);
      return true;
    },
  });
  get('chat-control-pc').addEventListener('click', () => {
    if (attachments.files.length) return toast('Уберите вложения перед управлением ПК.');
    const query = get('chat-input-text').value;
    prepareChat(isPCRequest(query) ? query : 'ПК, ' + query);
  });
  document.querySelectorAll('[data-visual-pc]').forEach(button => button.addEventListener('click', () => {
    if (attachments.files.length) return toast('Уберите вложения перед управлением ПК.');
    const draft = get('chat-input-text').value.trimStart()
      .replace(/^(?:пк|управление пк|на компьютере|на пк)(?:[,: ]+|$)/iu, '')
      .replace(/^(?:задача|автозадача)(?:[,: ]+|$)/iu, '');
    prepareChat('ПК, задача: ' + draft);
  }));
  get('chat-input-text').addEventListener('input', updateComposer);
  get('chat-history-box').addEventListener('scroll', (event) => {
    const log = event.currentTarget;
    followChat = log.scrollHeight - log.scrollTop - log.clientHeight <= 24;
  }, { passive: true });
  document.querySelector('[data-task-mode]').addEventListener('click', () => {
    const mode = get('ai-mode');
    mode.value = 'task';
    mode.dispatchEvent(new Event('change'));
    prepareChat(get('chat-input-text').value);
  });
  get('chat-details-toggle').addEventListener('click', () => {
    const details = get('chat-details');
    const open = details.hidden;
    details.hidden = !open;
    get('home-shell').dataset.detailsOpen = String(open);
    get('chat-details-toggle').setAttribute('aria-expanded', String(open));
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || document.querySelector('dialog[open]') || get('composer-tools').hidden) return;
    setComposerTools(false);
    get('composer-tools-toggle').focus();
  });
  document.querySelectorAll('.nav-tab-btn').forEach((button) => {
    button.addEventListener('click', () => selectTab(button.dataset.tab));
  });
  document.querySelectorAll('[data-tab-target]').forEach((button) => {
    button.addEventListener('click', () => selectTab(button.dataset.tabTarget, true));
  });
  document.querySelectorAll('[data-settings-target]').forEach((button) => {
    button.addEventListener('click', async () => {
      selectTab('settings');
      await preferencesReady;
      const target = get(button.dataset.settingsTarget);
      if (!target) return;
      settingsPages.reveal(target);
      target.scrollIntoView({ block: 'start' });
      if (target.tabIndex < 0) target.tabIndex = -1;
      target.focus({ preventScroll: true });
    });
  });

  get('chat-form').addEventListener('submit', sendChat);
  get('btn-stop-chat').addEventListener('click', cancelChat);
  get('btn-clear-chat').addEventListener('click', clearChat);
  for (const id of ['stt-toggle', 'pill-stt-toggle', 'btn-speech-trigger', 'home-mic-trigger']) {
    get(id).addEventListener('click', () => refreshStt(!stt.running));
  }
  for (const id of ['theme-select', 'ai-mode', 'voice-select']) {
    get(id).addEventListener('change', () => {
      renderSettings();
      if (id === 'ai-mode') feedback('ai-mode-feedback', savedSettings?.mode === get('ai-mode').value ? '' : 'Режим выбран для этого чата');
      feedback('settings-feedback', settingsChanged() ? 'Есть несохранённые изменения' : '');
    });
  }
  get('settings-form').addEventListener('submit', saveSettings);
  get('discard-settings').addEventListener('click', () => {
    applySettings(savedSettings);
    feedback('settings-feedback', '');
  });
  get('voice-preview-form').addEventListener('submit', previewVoice);
  initDesktopActions();
  initPersonalWidgets();
  const initialTab = new URLSearchParams(location.search).get('tab');
  if (['flows', 'workshop'].includes(initialTab)) selectTab(initialTab);

  onPywebviewReady((bridge) => {
    if (!bridge) return;
    api = bridge;
    refreshPCMode();
    restoreConversation();
    workbench.connect(api);
    commands.connect(api);
    if (currentTab === 'flows') commands.open();
    preferencesReady = import('./preferences.mjs')
      .then(({ initPreferences }) => initPreferences(api))
      .then(() => settingsPages.populate())
      .catch(() => {
        get('preferences').textContent = 'Не удалось загрузить настройки профиля.';
      });
    library = initLibrary(api, renderSettings, service => {
      if (savedSettings?.voice.startsWith(service + ':')) savedSettings.voice = 'xenia';
      return savedSettings?.voice || 'xenia';
    });
    if (api.get_ws_config) stream.start();
    loadSettings();
    refreshStt();
    refreshClickThrough();
    updateDesktopActions();
  });
  window.addEventListener('pagehide', () => {
    chatArchive.persist();
    stream.stop();
    modelPreview?.dispose?.();
    modelPreview = null;
  });
  window.addEventListener('pageshow', (event) => {
    if (event.persisted && currentTab === 'workshop') workshop.open();
    if (event.persisted && currentTab === 'model' && !modelPreview && !modelLoading) loadPreview();
    if (!event.persisted || !api) return;
    if (api.get_ws_config) stream.start();
    if (!settingsChanged()) loadSettings();
    refreshStt();
    refreshClickThrough();
    syncWorkspace();
  });
  window.addEventListener('focus', refreshClickThrough);
}

function selectTab(name, focus = false) {
  const pane = get(`tab-${name}`);
  if (!pane) return;
  currentTab = name;
  get('app-container').dataset.view = name;
  document.querySelectorAll('.tab-pane').forEach((section) => section.classList.toggle('active', section === pane));
  document.querySelectorAll('.nav-tab-btn').forEach((button) => {
    const selected = button.dataset.tab === name;
    button.classList.toggle('active', selected);
    if (selected) {
      button.setAttribute('aria-current', 'page');
      if (focus) button.focus();
    } else {
      button.removeAttribute('aria-current');
    }
  });
  document.querySelector('.main-viewport').scrollTop = 0;
  syncWorkspace();
  deskArt.show(name);
  if (name === 'flows') commands.open();
  if (name === 'workshop') workshop.open();
  modelPreview?.setVisible(name === 'model');
  if (name === 'model' && !modelPreview && !modelLoading) loadPreview();
}

async function loadPreview() {
  modelLoading = true;
  const status = get('model-preview-status');
  status.textContent = 'Загрузка предпросмотра…';
  try {
    const { loadModelPreview } = await import('./model_preview.mjs');
    modelPreview = await loadModelPreview(get('model-preview-canvas'), status, document.querySelectorAll('#model-preview-cues button'));
    modelPreview.setVisible(currentTab === 'model');
  } catch (error) {
    status.textContent = 'Предпросмотр модели недоступен';
    console.error('VRM preview failed', error);
  } finally {
    modelLoading = false;
  }
}

function getSettingsDraft() {
  return { theme: get('theme-select').value, mode: get('ai-mode').value, voice: get('voice-select').value };
}

function settingsChanged() {
  return Boolean(savedSettings) && Object.entries(getSettingsDraft()).some(([key, value]) => savedSettings[key] !== value);
}

function renderSettings() {
  const draft = getSettingsDraft();
  const editable = Boolean(savedSettings && api?.save_settings) && !settingsBusy;
  for (const id of ['theme-select', 'ai-mode', 'voice-select']) get(id).disabled = !editable;
  settingsPages.render();
  document.querySelectorAll('[data-mode]').forEach(button => {
    button.disabled = !editable;
    button.setAttribute('aria-pressed', String(button.dataset.mode === draft.mode));
  });
  get('ai-save').disabled = !editable || savedSettings?.mode === draft.mode || !playable(draft.voice);
  get('btn-test-tts-speak').disabled = settingsBusy || voicePreviewBusy || !savedSettings ||
    !playable(draft.voice) || !api?.speak_text;
  library?.refresh();
  const savedVoice = Array.from(get('voice-select').options).find(option => option.value === savedSettings?.voice);
  if (savedVoice) {
    const label = savedVoice.text.replace(/\s*\([^)]*\)$/, '');
    get('command-voice-name').textContent = (savedVoice.value.includes(':') ? 'Облако · ' : 'Локально · ') + label;
  }
  get('voice-save').disabled = !editable || !playable(draft.voice) || !settingsChanged();
  const save = get('save-settings');
  save.disabled = settingsBusy || !(savedSettings ? api?.save_settings : api?.get_settings);
  save.textContent = savedSettings ? 'Сохранить настройки' : 'Загрузить настройки';
  get('discard-settings').disabled = !editable || !settingsChanged();
  if (savedSettings && document.documentElement.dataset.theme !== draft.theme) {
    document.documentElement.dataset.theme = draft.theme;
    deskArt.refresh();
  }
  get('chat-mode-label').textContent = `Режим «${MODES[draft.mode]}»`;
  get('agent-mode').textContent = MODES[draft.mode];
}

function applySettings(result) {
  if (!result || !THEMES.includes(result.theme) || !Object.hasOwn(MODES, result.mode) ||
      typeof result.voice !== 'string' || !result.voice) throw new Error('Некорректные настройки приложения');
  savedSettings = { theme: result.theme, mode: result.mode, voice: result.voice };
  get('theme-select').value = result.theme;
  get('ai-mode').value = result.mode;
  const voice = get('voice-select');
  if (!Array.from(voice.options).some((option) => option.value === result.voice)) {
    const option = node('option', '', result.voice);
    option.value = result.voice;
    voice.add(option);
  }
  voice.value = result.voice;
  try {
    localStorage.setItem('astra_saved_theme', result.theme);
  } catch {
    // The desktop settings remain authoritative if the prepaint cache is unavailable.
  }
  renderSettings();
}

async function loadSettings() {
  if (settingsBusy || !api?.get_settings) return;
  settingsBusy = true;
  renderSettings();
  feedback('settings-feedback', 'Загрузка настроек…');
  try {
    applySettings(await api.get_settings());
    library?.showSelected();
    feedback('settings-feedback');
  } catch (error) {
    feedback('settings-feedback', errorMessage(error, 'Не удалось загрузить настройки'), 'error');
  } finally {
    settingsBusy = false;
    renderSettings();
  }
}

async function saveSettings(event) {
  event.preventDefault();
  if (!savedSettings) return loadSettings();
  if (settingsBusy || !api?.save_settings) return;
  settingsBusy = true;
  renderSettings();
  feedback('settings-feedback', 'Сохранение…');
  try {
    applySettings(await api.save_settings(getSettingsDraft()));
    feedback('settings-feedback', 'Настройки сохранены');
    if (currentTab === 'voice') feedback('library-status', 'Настройки сохранены');
    feedback('ai-mode-feedback', currentTab === 'ai' ? 'Режим сохранён' : '');
  } catch (error) {
    feedback('settings-feedback', errorMessage(error, 'Не удалось сохранить настройки'), 'error');
    if (currentTab === 'voice') feedback('library-status', 'Не удалось сохранить настройки. Проверьте голос.', 'error');
    if (currentTab === 'ai') feedback('ai-mode-feedback', errorMessage(error, 'Не удалось сохранить режим'), 'error');
  } finally {
    settingsBusy = false;
    renderSettings();
  }
}

function renderStt() {
  const canToggle = Boolean(api?.toggle_offline_stt && api?.get_offline_stt_state);
  const running = stt.running === true;
  const label = running ? 'Слушает' : stt.available === false ? 'Недоступен' : stt.running === false ? 'Выключен' : 'Ожидание';
  for (const id of ['stt-toggle', 'pill-stt-toggle', 'btn-speech-trigger', 'home-mic-trigger']) {
    const button = get(id);
    button.disabled = sttBusy || !canToggle;
    button.setAttribute('aria-pressed', String(running));
  }
  get('stt-toggle').textContent = running ? 'Выключить микрофон' : 'Включить микрофон';
  get('home-mic-action').textContent = running ? 'Выключить микрофон' : 'Включить микрофон';
  get('pill-stt-toggle').classList.toggle('active', running);
  get('btn-speech-trigger').classList.toggle('listening', running);
  get('titlebar-audio-wave').classList.toggle('listening', running);
  get('stt-status-text').textContent = running ? 'Слушает' : 'Микрофон';
  get('agent-microphone').textContent = label;
  feedback('voice-stt-feedback', stt.error || '', stt.error ? 'error' : '');
  scheduleMic();
}

async function refreshStt(enabled) {
  if (sttBusy || !api?.get_offline_stt_state) return;
  sttBusy = true;
  renderStt();
  let failure = '';
  if (typeof enabled === 'boolean' && api.toggle_offline_stt) {
    const fallback = enabled ? 'Не удалось включить микрофон' : 'Не удалось выключить микрофон';
    try {
      const success = await api.toggle_offline_stt(enabled);
      if (success === true) stt.running = enabled;
      else failure = fallback;
    } catch (error) {
      failure = errorMessage(error, fallback);
    }
  }

  try {
    const result = await api.get_offline_stt_state();
    if (typeof result?.running !== 'boolean') throw new Error('Некорректное состояние микрофона');
    stt = { ...result, error: result.error || failure };
  } catch (error) {
    stt.error = failure || errorMessage(error, 'Не удалось проверить состояние микрофона');
  } finally {
    sttBusy = false;
    if (!stt.running) Object.assign(mic, { level: 0, speech: false, message: '' });
    window.dispatchEvent(new CustomEvent('astra-mic', {
      detail: { type: 'mic.state', running: stt.running, message: mic.message, error: stt.error },
    }));
    renderStt();
  }
  if (typeof enabled === 'boolean' && stt.error && currentTab !== 'voice') toast(stt.error);
}

function renderConnection() {
  const ready = stream.state === 'ready';
  const turn = turns.get(activeTurnId);
  const label = CONNECTION_LABELS[stream.state];
  get('agent-status').dataset.state = ready && turn ? 'busy' : stream.state;
  get('agent-connection-state').textContent = turn ? (turn.stopping ? 'Остановка ответа…' : 'Обработка запроса…') : label;
  get('titlebar-connection-label').textContent = ready ? 'Подключено' : label;
  get('pill-ai-status').classList.toggle('active', ready);
  get('pill-ai-status').querySelector('.status-dot').classList.toggle('status-dot-online', ready);
  get('ai-connection-state').textContent = label;
  get('btn-send-chat').disabled = !ready || Boolean(threadSwitch) || switchFailed || Boolean(attachments?.busy);
  const stop = get('btn-stop-chat');
  stop.hidden = !ready || !turn || turn.thread !== chatArchive.active;
  stop.disabled = Boolean(turn?.stopping);
}

function handleConnection(connection) {
  if (api && 'command_bar_connected' in api) {
    Promise.resolve(api.command_bar_connected(connection === 'ready')).catch(() => {});
  }
  if (connection !== 'ready') {
    pc?.stop();
    deferredTelemetry = null;
    if (turns.size) {
      for (const id of turns.keys()) finishTurn(id, 'Связь прервана');
      feedback('chat-feedback', 'Связь прервана во время ответа', 'error');
    }
    get('telemetry-live-pill').textContent = hasTelemetry ? 'Нет связи' : 'Ожидание';
    get('telemetry-live-pill').classList.remove('clay-pill-active');
  }
  renderConnection();
}

function renderTelemetry(message) {
  if (currentTab !== 'desktop' || document.hidden) {
    deferredTelemetry = message;
    return;
  }
  deferredTelemetry = null;
  let valid = 0;
  for (const key of ['cpu', 'ram', 'gpu']) {
    if (message[key] === null) {
      get(`${key}-gauge-circle`).style.width = '0%';
      get(`${key}-val-text`).textContent = '—';
      continue;
    }
    if (!Number.isFinite(message[key])) continue;
    valid += 1;
    const value = Math.max(0, Math.min(100, message[key]));
    const gauge = get(`${key}-gauge-circle`);
    gauge.style.width = `${value}%`;
    gauge.dataset.high = String(value > 80);
    get(`${key}-val-text`).textContent = `${Math.round(value)}%`;
  }
  if (!valid) return;
  hasTelemetry = true;
  get('telemetry-live-pill').textContent = 'Обновляется';
  get('telemetry-live-pill').classList.add('clay-pill-active');
  get('telemetry-updated-time').textContent = `Обновлено в ${CLOCK.format(new Date())}`;
}

async function refreshPCMode() {
  if (!api || !('pc_preferences' in api)) return;
  try {
    const prefs = await api.pc_preferences();
    if (!prefs || !['direct', 'background', 'review'].includes(prefs.mode)) return;
    get('pc-live-settings').hidden = false;
    get('pc-live-mode').value = prefs.mode;
    get('pc-forget-model').hidden = !prefs.cloud;
    get('pc-forget-model').title = prefs.model || '';
  } catch { /* A non-interactive backend only supports reviewed PC input. */ }
}

function setComposerTools(open) {
  get('composer-tools').hidden = !open;
  get('composer-tools-toggle').setAttribute('aria-expanded', String(open));
  if (open) {
    refreshPCMode();
    get('attach-files').focus();
    attachments?.refreshScreen();
  }
}

function updateComposer() {
  const text = get('chat-input-text').value;
  const hint = get('pc-hint');
  hint.hidden = !isPCRequest(text) || Boolean(attachments?.files.length);
  if (!hint.hidden) {
    const direct = !get('pc-live-settings').hidden && get('pc-live-mode').value !== 'review';
    hint.textContent = !get('screen-active').hidden && /^(?:посмотри|взгляни)(?: сюда| на это)?[.!? ]*$/iu.test(text.trim())
      ? 'Астра посмотрит на выбранный экран. Для одного окна скажите «Опиши окно».'
      : isWindowLook(text)
      ? (direct ? 'Астра прочитает выделение или видимый текст активного окна.' :
         'Выберите окно для чтения. Астра проверит видимый текст и доступное выделение.')
      : /^пк,\s*(?:напиши|отправь|удали|измени|очисти) /iu.test(text)
      ? 'Откройте чат в мессенджере. Перед действием проверьте получателя и текст на снимке.'
      : direct ? (get('pc-live-mode').value === 'background'
        ? 'В фоне · Назовите приложение и оставьте его видимым. Esc — остановить.'
        : 'Астра найдёт активное или названное приложение и начнёт работу сразу. Esc — остановить.')
      : /^(?:пк[,: ]+задача|автозадача)(?:[,: ]|$)/iu.test(text.trimStart())
      ? 'Например, «Перенеси заголовок из браузера в Блокнот». Выберите окна один раз или проверяйте каждый шаг. Esc — остановить.'
      : 'Мышь и клавиатура · «ЛКМ 120 80», «Нажми Ctrl+F» или «Серия: ЛКМ 120 80; нажми Ctrl+A». Esc — остановить.';
  }
  get('chat-form').dataset.empty = String(!text.trim() && !attachments?.files.length);
  get('chat-web-search').setAttribute('aria-pressed', String(text.startsWith(webPrompt)));
}

function searchDraft() {
  return get('chat-input-text').value.replace(/^найди (?:в интернете|в истории|файл) /iu, '');
}

function prepareChat(text) {
  const input = get('chat-input-text');
  input.value = text;
  setComposerTools(false);
  updateComposer();
  input.focus();
  input.setSelectionRange(text.length, text.length);
}

function visibleHome() {
  return currentTab === 'home' && !document.hidden;
}

function syncWorkspace() {
  if (currentTab === 'desktop' && !document.hidden && deferredTelemetry) renderTelemetry(deferredTelemetry);
  if (!visibleHome()) {
    if (chatFrame !== null) cancelAnimationFrame(chatFrame);
    if (micFrame !== null) cancelAnimationFrame(micFrame);
    chatFrame = micFrame = null;
    if (currentTab === 'voice') scheduleMic();
    return;
  }
  if (chatDirty) renderConversation();
  scrollChat();
  scheduleMic();
}

function createBubble(message) {
  const row = node('div', `chat-msg chat-msg-${message.sender}`);
  const bubble = node('div', 'chat-bubble');
  const content = node('span', 'chat-bubble-text');
  const status = node('small', 'chat-turn-state');
  const sources = node('div', 'source-list');
  sources.setAttribute('aria-label', 'Источники');
  bubble.append(content, sources, status);
  attachments.render(message, bubble);
  row.append(bubble);
  chatRows.set(message, { row, content, status, sources, renderedSources: null });
  updateBubble(message);
  return row;
}

function updateBubble(message) {
  const view = chatRows.get(message);
  if (!view) return;
  if (view.content.textContent !== message.text) view.content.textContent = message.text;
  if (view.status.textContent !== message.status) view.status.textContent = message.status;
  if (searchOffer?.message === message && !view.searchButton) {
    const { token, query } = searchOffer;
    const button = node('button', 'source-link search-once');
    button.type = 'button';
    button.append(icon('link'), node('span', '', 'Открыть в Google · ' + query));
    button.title = 'Отправить в Google только этот запрос · ' + query;
    button.addEventListener('click', async () => {
      button.disabled = true;
      clearSearchOffer();
      try {
        if (await api.open_search_once(token)) return;
      } catch { /* The request can expire or be revoked by a profile change. */ }
      toast('Поиск не открылся. Повторите запрос в чате.');
    });
    view.searchButton = button;
    view.sources.after(button);
  }
  if (view.renderedSources === message.sources) return;
  view.renderedSources = message.sources;
  view.sources.hidden = !message.sources.length;
  view.sources.replaceChildren(...message.sources.map((source) => {
    const link = node('button', 'source-link');
    link.type = 'button';
    link.disabled = !api?.open_source;
    link.title = source.snippet || source.url;
    link.append(icon('link'), node('span', '', source.title));
    link.addEventListener('click', async () => {
      try {
        const result = await api.open_source(source.url);
        if (result === false || result?.error) toast(result?.error || 'Не удалось открыть источник.');
      } catch {
        toast('Не удалось открыть источник.');
      }
    });
    return link;
  }));
}

function renderConversation() {
  const thread = chatArchive.active;
  const messages = thread?.messages || [];
  const empty = get('chat-empty');
  chatRows.clear();
  pendingReplies.clear();
  get('chat-history-box').replaceChildren(empty, ...messages.map(createBubble));
  empty.hidden = Boolean(messages.length);
  get('conversation-top').hidden = !messages.length;
  get('current-chat-title').textContent = thread?.title || 'Чат с Астрой';
  get('home-shell').dataset.empty = String(!messages.length);
  renderedThread = thread;
  chatDirty = false;
}

function clearSearchOffer() {
  if (searchOffer) chatRows.get(searchOffer.message)?.searchButton?.remove();
  searchOffer = null;
}

function restoreConversation() {
  if (!api?.new_conversation) return;
  switchFailed = false;
  const thread = chatArchive.ensure();
  const previous = threadSwitch;
  const pending = Promise.resolve(previous).then(async () => {
    if (threadSwitch !== pending) return;
    if (!await api.new_conversation(conversationHistory(thread), thread.id)) {
      // Never send a new question with context from a different chat.
      if (!await api.new_conversation([])) throw new Error();
      toast('История недоступна. Начат разговор без контекста.');
    }
  }).catch(() => {
    if (threadSwitch !== pending) return;
    switchFailed = true;
    feedback('chat-feedback', 'Не удалось сменить чат. Откройте новый чат и вернитесь к нужной беседе.', 'error');
  }).finally(() => {
    if (threadSwitch !== pending) return;
    threadSwitch = null;
    renderConnection();
  });
  threadSwitch = pending;
  renderConnection();
}

function selectConversation() {
  if (pc?.active && activeTurnId) stream.send('turn.cancel', { id: activeTurnId });
  pc?.stop();
  attachments?.reset();
  clearSearchOffer();
  restoreConversation();
  followChat = true;
  get('chat-input-text').value = '';
  setComposerTools(false);
  updateComposer();
  feedback('chat-feedback');
  chatDirty = true;
  syncWorkspace();
  renderConnection();
}

function showSearchMatch(message) {
  const view = chatRows.get(message);
  if (!view) return;
  followChat = false;
  view.row.scrollIntoView({ block: 'center' });
  view.content.animate([{ backgroundColor: 'var(--accent-cyan-dim)' }, { backgroundColor: 'transparent' }],
    { duration: 1800 });
}

function showChatMessage(thread, message) {
  if (thread !== chatArchive.active) return;
  if (!visibleHome()) {
    chatDirty = true;
    return;
  }
  if (chatDirty || renderedThread !== thread) {
    renderConversation();
  } else if (!chatRows.has(message)) {
    if (chatRows.size >= thread.messages.length) {
      const oldest = chatRows.keys().next().value;
      chatRows.get(oldest).row.remove();
      chatRows.delete(oldest);
      pendingReplies.delete(oldest);
    }
    get('chat-history-box').append(createBubble(message));
    get('current-chat-title').textContent = thread.title;
  } else {
    pendingReplies.add(message);
  }
  scrollChat();
}

function scrollChat() {
  if (chatFrame !== null || !visibleHome()) return;
  chatFrame = requestAnimationFrame(() => {
    chatFrame = null;
    for (const message of pendingReplies) updateBubble(message);
    pendingReplies.clear();
    const history = get('chat-history-box');
    if (followChat) history.scrollTop = history.scrollHeight;
  });
}

function scheduleMic() {
  if (micFrame !== null || document.hidden || (currentTab !== 'home' && currentTab !== 'voice')) return;
  micFrame = requestAnimationFrame(() => {
    micFrame = null;
    const chat = currentTab === 'home';
    const readout = get(chat ? 'chat-mic-readout' : 'voice-mic-readout');
    const running = stt.running === true;
    const hidden = chat && !running && !mic.message && !stt.error;
    if (readout.hidden !== hidden) readout.hidden = hidden;
    const speaking = String(running && mic.speech);
    if (readout.dataset.speech !== speaking) readout.dataset.speech = speaking;
    const level = String(running ? mic.level : 0);
    if (readout.style.getPropertyValue('--mic-level') !== level) {
      readout.style.setProperty('--mic-level', level);
      readout.querySelector('[role=meter]').setAttribute('aria-valuenow', String(Math.round(Number(level) * 100)));
    }
    const label = sttBusy ? 'Проверка состояния…' : chat && stt.error ? stt.error :
      running && mic.speech ? 'Слышу вас' : mic.message || (running ? 'Микрофон слушает' : 'Микрофон выключен');
    const text = get(chat ? 'chat-mic-label' : 'voice-stt-state');
    if (text.textContent !== label) text.textContent = label;
  });
}

function receiveMic(message) {
  window.dispatchEvent(new CustomEvent('astra-mic', { detail: message }));
  if (message.type === 'mic.state') {
    if (typeof message.running === 'boolean') stt.running = message.running;
    stt.error = message.error || '';
    mic.speech = false;
    mic.message = typeof message.message === 'string' ? message.message : '';
    if (message.wake_name && mic.message === 'Жду обращения по имени') {
      mic.message = 'Для команды скажите «' + message.wake_name + ', …»';
    }
    if (!stt.running) Object.assign(mic, { level: 0, speech: false });
    renderStt();
    return;
  }
  if (!Number.isFinite(message.level)) return;
  const level = Math.round(Math.max(0, Math.min(1, message.level)) * 16) / 16;
  const speech = message.speech === true;
  if (mic.level === level && mic.speech === speech) return;
  Object.assign(mic, { level, speech });
  scheduleMic();
}

function startTurn(id, text, recognized = false, privateRequest = false) {
  clearSearchOffer();
  const thread = chatArchive.ensure();
  const turn = { thread, reply: null, stopping: false };
  turns.set(id, turn);
  activeTurnId = id;
  if (text) {
    // A reply may contain only the dictated text. Keep it private even
    // before the asynchronous backend can classify the next typed turn.
    const control = privateRequest || isPCRequest(text) || (pendingPCReply.get(thread) > performance.now());
    pendingPCReply.delete(thread);
    if (control) pc.start(id);
    const user = chatArchive.append(thread, 'user', text, recognized ? 'Голосовой ввод' : '', control);
    turn.question = user;
    showChatMessage(thread, user);
    chatArchive.persist();
  }
  feedback('chat-feedback');
  renderConnection();
  return turn;
}

async function sendChat(event) {
  event.preventDefault();
  const input = get('chat-input-text');
  if (attachments.busy) return;
  const files = attachments.files;
  const text = input.value.trim() || (files.length ? 'Опиши и проанализируй вложения.' : '');
  if (!text) return;
  if (files.length && isPCRequest(text)) return toast('Отправьте команду управления ПК отдельно от вложений.');
  if (new TextEncoder().encode(text).length > 8192) {
    feedback('chat-feedback', 'Сообщение слишком длинное. Сократите его и отправьте снова.', 'error');
    return;
  }
  if (stream.state !== 'ready' || threadSwitch || switchFailed) return;

  const id = crypto.randomUUID();
  if (files.length) {
    const thread = chatArchive.ensure();
    const turn = startTurn(id, text);
    attachments.show(turn.question, files, chatRows.get(turn.question)?.row);
    const result = await attachments.send(id, text, get('ai-mode').value, thread.id);
    if (thread !== chatArchive.active) {
      if (!result?.queued) finishTurn(id, 'Не отправлено');
      return;
    }
    if (!result?.queued) {
      finishTurn(id, 'Не отправлено');
      renderConnection();
      feedback('chat-feedback', result?.error || 'Не удалось отправить вложения.', 'error');
      return;
    }
  } else if (!stream.send('chat.send', { id, text, mode: get('ai-mode').value })) {
    feedback('chat-feedback', 'Отправка прервана. Сообщение осталось в поле ввода.', 'error');
    return;
  }
  if (!files.length || input.value.trim() === text) input.value = '';
  followChat = true;
  updateComposer();
  setComposerTools(false);
  if (!files.length) startTurn(id, text);
}

function cancelChat() {
  const turn = turns.get(activeTurnId);
  if (!turn || turn.stopping || turn.thread !== chatArchive.active) return;
  pc.stop();
  if (!stream.send('turn.cancel', { id: activeTurnId })) return;
  turn.stopping = true;
  renderConnection();
}

async function deleteConversation(thread) {
  if (!api?.delete_conversation) return;
  try {
    await threadSwitch;
    if (!await api.delete_conversation(thread.id)) throw new Error();
  } catch {
    toast('Не удалось удалить запросы этого чата из памяти Астры.');
  }
}

function clearChat() {
  const thread = chatArchive.active;
  if (!thread) return;
  if (turns.get(activeTurnId)?.thread === thread) cancelChat();
  thread.removed = true;
  chatArchive.removeActive();
}

function finishTurn(id, status = '') {
  pc.finish(id);
  const turn = turns.get(id);
  if (turn && !turn.thread.removed) {
    if (status) {
      turn.reply ??= chatArchive.append(turn.thread, 'astra', '');
      turn.reply.status = status;
    }
    if (turn.reply) {
      showChatMessage(turn.thread, turn.reply);
      if (visibleHome() && turn.thread === chatArchive.active) {
        updateBubble(turn.reply);
        pendingReplies.delete(turn.reply);
      }
    }
    chatArchive.persist();
    chatArchive.refreshSearch();
  }
  turns.delete(id);
  finishedTurns.set(id, turn);
  if (finishedTurns.size > 128) finishedTurns.delete(finishedTurns.keys().next().value);
  if (activeTurnId === id) activeTurnId = null;
}

function handleMessage(message) {
  const { type, id, text } = message;
  if (type === 'pc.review' || type === 'pc.review.done' || type === 'pc.status') {
    const turn = turns.get(id);
    if (!turn || turn.stopping || turn.thread !== chatArchive.active || id !== activeTurnId) return;
    if (type === 'pc.review') pc.review(message);
    else if (type === 'pc.review.done') pc.dismiss?.(message.token);
    else feedback('chat-feedback', message.message);
    return;
  }
  if (type === 'telemetry') {
    renderTelemetry(message);
    return;
  }
  if (type === 'mic.level' || type === 'mic.state') {
    receiveMic(message);
    return;
  }
  if (type === 'chat.screen') {
    const turn = turns.get(id);
    if (turn?.question && api?.screen_preview) {
      api.screen_preview(message.token).then(file => {
        if (file && !turn.thread.removed && turn.thread === chatArchive.active)
          attachments.show(turn.question, [file], chatRows.get(turn.question)?.row);
      }).catch(() => toast('Снимок недоступен.'));
    }
    return;
  }
  if (type === 'chat.sources') {
    if (typeof id !== 'string' || !TURN_ID.test(id)) return;
    const sources = safeSources(message.items);
    if (!sources.length) return;
    const done = finishedTurns.has(id);
    const turn = done ? finishedTurns.get(id) : turns.get(id) || startTurn(id);
    if (!turn || turn.thread.removed) return;
    turn.reply ??= chatArchive.append(turn.thread, 'astra', '');
    turn.reply.sources = safeSources([...turn.reply.sources, ...sources]);
    showChatMessage(turn.thread, turn.reply);
    if (done) chatArchive.persist();
    return;
  }
  if (type === 'voice.done' || type === 'error' || type === 'warning') {
    if (commands?.receive(message)) return;
    if (voicePreviewId && id === voicePreviewId) {
      showVoiceEvent(message);
      return;
    }
    if (voicePreviewBusy && id && !turns.has(id) && earlyVoiceEvents.length < 16) {
      earlyVoiceEvents.push(message);
      return;
    }
    if (type === 'voice.done') return;
    const turn = turns.get(id);
    if ((!turn || turn.thread === chatArchive.active) && typeof message.message === 'string') {
      feedback('chat-feedback', message.message, type);
    }
    if (type === 'error' && typeof id === 'string' && TURN_ID.test(id)) {
      finishTurn(id, 'Ответ прерван');
      renderConnection();
    }
    return;
  }
  if (typeof id !== 'string' || !TURN_ID.test(id) || finishedTurns.has(id) || typeof text !== 'string') return;
  if (type === 'chat.user') {
    if (!turns.has(id) && text) startTurn(id, text, true, message.local_preview);
    return;
  }
  if (type !== 'chat.delta' && type !== 'chat.done') return;
  const turn = turns.get(id);
  if (!turn) return;
  if (!turn.thread.removed && (text || turn.reply || message.cancelled)) {
    turn.reply ??= chatArchive.append(turn.thread, 'astra', '');
    if (message.local_preview) turn.reply.localPreview = true;
    if (message.pc_clarification === true && message.local_preview === true && id === activeTurnId) {
      pendingPCReply.set(turn.thread, performance.now() + 90000);
    }
    turn.reply.text = type === 'chat.done' ? text : turn.reply.text + text;
    showChatMessage(turn.thread, turn.reply);
  }
  if (type === 'chat.done') {
    if (!get('screen-active').hidden) attachments?.refreshScreen();
    if (turn.question?.localPreview && id === activeTurnId) feedback('chat-feedback');
    if (!message.cancelled && turn.question && turn.reply && ['user', 'game'].includes(message.memory_scope)) {
      turn.question.pair = turn.reply.pair = id;
      turn.reply.scope = message.memory_scope;
    }
    const offer = message.search_offer;
    if (!message.cancelled && turn.reply && turn.thread === chatArchive.active && id === activeTurnId &&
        api?.open_search_once && typeof offer?.token === 'string' && /^[a-f0-9]{32}$/.test(offer.token) &&
        typeof offer.query === 'string' && offer.query.length <= 800) {
      // Keep the token outside localStorage and never parse links or actions out of reply text.
      searchOffer = { message: turn.reply, token: offer.token, query: offer.query };
    }
    finishTurn(id, message.cancelled ? 'Ответ остановлен' :
      message.launch_sent === true && text ? 'Windows приняла команду запуска' : '');
    renderConnection();
  }
}

function showVoiceEvent(message) {
  if (message.type === 'voice.done') {
    if (!voicePreviewIssue) {
      feedback('voice-preview-status', message.cancelled ? 'Озвучка остановлена' : 'Проверка озвучки завершена');
    }
    // Keep this id until the next preview so delayed warnings stay out of chat.
  } else {
    voicePreviewIssue = true;
    feedback('voice-preview-status', message.message, message.type);
  }
}

async function previewVoice(event) {
  event.preventDefault();
  const voice = get('voice-select').value;
  if (voicePreviewBusy || !savedSettings || !api?.speak_text || !playable(voice)) return;
  const text = get('tts-test-input').value.trim();
  if (!text) return;
  voicePreviewId = undefined;
  voicePreviewIssue = false;
  voicePreviewBusy = true;
  renderSettings();
  feedback('voice-preview-status', 'Отправка фразы…');
  try {
    const result = await api.speak_text(text, voice);
    if (result?.queued !== true) throw new Error(result?.error || 'Не удалось запустить озвучку');
    voicePreviewId = result.id;
    feedback('voice-preview-status', 'Фраза поставлена в очередь');
  } catch (error) {
    feedback('voice-preview-status', errorMessage(error, 'Не удалось запустить озвучку'), 'error');
  } finally {
    voicePreviewBusy = false;
    for (const message of earlyVoiceEvents.splice(0)) handleMessage(message);
    renderSettings();
  }
}

const DESKTOP_ACTIONS = {
  'btn-win-minimize': 'window_minimize',
  'btn-win-maximize': 'window_maximize',
  'btn-win-close': 'window_close',
  'btn-toggle-avatar': 'toggle_avatar',
};

function updateDesktopActions() {
  updateNoteExport();
  for (const [id, action] of Object.entries(DESKTOP_ACTIONS)) get(id).disabled = !api?.[action];
  get('pill-clickthrough-toggle').disabled = !api?.toggle_click_through;
  document.querySelectorAll('.btn-jarvis-cmd').forEach((button) => { button.disabled = !api?.execute_jarvis_action; });
  if (get('jarvis-commands').open && api?.execute_jarvis_action) feedback('jarvis-feedback', '');
}

function renderClickThrough() {
  const button = get('pill-clickthrough-toggle');
  button.classList.toggle('active', clickThrough);
  button.setAttribute('aria-pressed', String(clickThrough));
}

async function refreshClickThrough() {
  if (!api?.get_click_through) return;
  try {
    const current = await api.get_click_through();
    if (typeof current === 'boolean') clickThrough = current;
    renderClickThrough();
  } catch (error) {
    toast(errorMessage(error, 'Не удалось проверить сквозной клик'));
  }
}

function initDesktopActions() {
  for (const [id, action] of Object.entries(DESKTOP_ACTIONS)) {
    get(id).addEventListener('click', async () => {
      try {
        await api?.[action]?.();
      } catch (error) {
        toast(errorMessage(error, 'Не удалось изменить состояние окна'));
      }
    });
  }
  const clickToggle = get('pill-clickthrough-toggle');
  clickToggle.addEventListener('click', async () => {
    if (!api?.toggle_click_through) return;
    clickToggle.disabled = true;
    try {
      await refreshClickThrough();
      const current = await api.toggle_click_through(!clickThrough);
      if (typeof current === 'boolean') clickThrough = current;
      renderClickThrough();
    } catch (error) {
      toast(errorMessage(error, 'Не удалось изменить режим сквозного клика'));
    } finally {
      clickToggle.disabled = false;
    }
  });
  get('command-system').addEventListener('click', () => {
    feedback('jarvis-feedback', api?.execute_jarvis_action ? '' : 'Системные действия сейчас недоступны.');
    get('jarvis-commands').showModal();
  });
  document.querySelectorAll('.btn-jarvis-cmd').forEach((button) => {
    button.addEventListener('click', async () => {
      if (!api?.execute_jarvis_action) return;
      button.disabled = true;
      try {
        const result = await api.execute_jarvis_action(button.dataset.cmd, {});
        if (result?.success !== true) throw new Error(result?.error || 'Не удалось выполнить команду');
        feedback('jarvis-feedback', result.result?.message || 'Команда выполнена');
      } catch (error) {
        feedback('jarvis-feedback', errorMessage(error, 'Не удалось выполнить команду'), 'error');
      } finally {
        button.disabled = false;
      }
    });
  });
}

function readLocal(key, fallback) {
  try {
    return JSON.parse(localStorage.getItem(key)) || fallback;
  } catch {
    return fallback;
  }
}

function writeLocal(key, data) {
  try {
    localStorage.setItem(key, JSON.stringify(data));
    return true;
  } catch {
    return false;
  }
}

function updateNoteExport() {
  const button = get('btn-note-markdown');
  button.disabled = !api?.save_note_markdown || button.hasAttribute('aria-busy') || !get('sticky-note-content').value.trim();
}

function initPersonalWidgets() {
  const tasks = readLocal('astra_tasks', { plans: [], groceries: [] });
  const taskTabs = document.querySelectorAll('[data-task-tab]');
  let taskTab = 'plans';

  function renderTasks() {
    const list = Array.isArray(tasks[taskTab]) ? tasks[taskTab] : (tasks[taskTab] = []);
    const finished = list.filter((task) => task.done).length;
    const percent = list.length ? Math.round(finished / list.length * 100) : 0;
    get('tasks-progress-ratio').textContent = list.length ? `${finished} из ${list.length} выполнено` : 'Нет задач';
    get('tasks-progress-pct').textContent = `${percent}%`;
    get('tasks-progress-bar').style.width = `${percent}%`;
    const container = get('tasks-container');
    container.replaceChildren();
    for (const task of list) {
      const item = node('div', `task-item${task.done ? ' completed' : ''}`);
      const left = node('div', 'task-left');
      const check = node('button', `task-checkbox${task.done ? ' checked' : ''}`, task.done ? '✓' : '');
      check.setAttribute('aria-pressed', String(Boolean(task.done)));
      check.setAttribute('aria-label', task.text);
      check.addEventListener('click', () => {
        task.done = !task.done;
        saveTasks();
      });
      const remove = node('button', 'task-delete-btn', '×');
      remove.setAttribute('aria-label', `Удалить задачу «${task.text}»`);
      remove.addEventListener('click', () => {
        tasks[taskTab] = list.filter((other) => other !== task);
        saveTasks();
      });
      left.append(check, node('span', 'task-text', task.text));
      item.append(left, remove);
      container.append(item);
    }
  }

  function saveTasks() {
    if (!writeLocal('astra_tasks', tasks)) toast('Не удалось сохранить задачи');
    renderTasks();
  }

  for (const button of taskTabs) {
    button.addEventListener('click', () => {
      taskTab = button.dataset.taskTab;
      for (const tab of taskTabs) {
        tab.classList.toggle('active', tab === button);
        tab.setAttribute('aria-pressed', String(tab === button));
      }
      renderTasks();
    });
  }
  get('task-add-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const input = get('new-task-input');
    const text = input.value.trim();
    if (!text) return;
    tasks[taskTab].push({ id: Date.now(), text, done: false });
    input.value = '';
    saveTasks();
  });
  renderTasks();

  const notes = readLocal('astra_notes', { currentKey: 'groceries', groceries: '', ideas: '' });
  const textarea = get('sticky-note-content');
  const exportButton = get('btn-note-markdown');
  const exportStatus = get('note-export-status');
  const noteTabs = [['groceries', get('btn-note-tab-groceries')], ['ideas', get('btn-note-tab-ideas')]];
  function selectNote(key) {
    notes.currentKey = key;
    textarea.value = notes[key] || '';
    for (const [tab, button] of noteTabs) {
      button.classList.toggle('active', tab === key);
      button.setAttribute('aria-pressed', String(tab === key));
    }
    get('sticky-save-status').textContent = '';
    exportStatus.textContent = '';
    updateNoteExport();
  }
  for (const [key, button] of noteTabs) button.addEventListener('click', () => selectNote(key));
  textarea.addEventListener('input', () => {
    notes[notes.currentKey] = textarea.value;
    get('sticky-save-status').textContent = writeLocal('astra_notes', notes) ? 'Сохранено в Astra' : 'Не удалось сохранить в Astra';
    exportStatus.textContent = '';
    updateNoteExport();
  });
  exportButton.addEventListener('click', async () => {
    if (exportButton.disabled) return;
    const key = notes.currentKey;
    const content = textarea.value;
    exportButton.setAttribute('aria-busy', 'true');
    updateNoteExport();
    exportStatus.textContent = '';
    const unchanged = () => notes.currentKey === key && textarea.value === content;
    try {
      const result = await api.save_note_markdown(key, content);
      if (!unchanged() || result?.cancelled) return;
      if (!result?.ok) {
        feedback('note-export-status', result?.error || 'Не удалось сохранить Markdown.', 'error');
      } else {
        feedback('note-export-status', 'Сохранено в «' + result.name + '».');
      }
    } catch {
      if (unchanged()) feedback('note-export-status', 'Не удалось сохранить Markdown.', 'error');
    } finally {
      exportButton.removeAttribute('aria-busy');
      updateNoteExport();
    }
  });
  selectNote(notes.currentKey === 'ideas' ? 'ideas' : 'groceries');

  const now = new Date();
  const date = now.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
  const dateKey = `${now.getFullYear()}-${now.getMonth() + 1}-${now.getDate()}`;
  get('calendar-date-header').textContent = `Сегодня · ${date}`;
  const events = readLocal('astra_calendar', {});
  if (!Array.isArray(events[dateKey])) events[dateKey] = [];
  const calendar = get('calendar-events-list');
  const form = get('calendar-form');
  const title = get('calendar-title');
  const time = get('calendar-time');

  function renderCalendar() {
    calendar.replaceChildren();
    const listed = events[dateKey].slice().sort((a, b) => a.time.localeCompare(b.time));
    if (!listed.length) calendar.append(node('p', 'telemetry-time', 'На сегодня событий нет'));
    for (const entry of listed) {
      const row = node('div', 'timeline-item');
      const remove = node('button', 'home-icon-button');
      remove.type = 'button';
      remove.setAttribute('aria-label', `Удалить событие «${entry.title}»`);
      remove.append(icon('trash'));
      remove.addEventListener('click', () => {
        events[dateKey] = events[dateKey].filter((other) => other !== entry);
        saveCalendar();
      });
      row.append(node('span', 'timeline-time-badge', entry.time), node('span', 'timeline-title', entry.title), remove);
      calendar.append(row);
    }
  }

  function saveCalendar() {
    if (!writeLocal('astra_calendar', events)) toast('Не удалось сохранить события.');
    renderCalendar();
  }

  get('btn-add-event').addEventListener('click', () => {
    form.hidden = !form.hidden;
    if (!form.hidden) title.focus();
  });
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (!title.value.trim() || !time.value) return;
    events[dateKey].push({ title: title.value.trim(), time: time.value });
    saveCalendar();
    form.reset();
    form.hidden = true;
    get('btn-add-event').focus();
  });
  renderCalendar();
}

document.addEventListener('DOMContentLoaded', init, { once: true });
// Register the private turn before the native runtime queues it. This leaves
// the chat draft and its attachments intact, even if Stop races with Start.
window.astraPCStart = (id, label) => {
  if (stream.state !== 'ready' || threadSwitch || switchFailed || !pc || pc.active
      || typeof id !== 'string' || !/^[0-9a-f]{32}$/u.test(id) || turns.has(id) || finishedTurns.has(id)
      || typeof label !== 'string' || !label.trim() || new TextEncoder().encode(label).length > 8192) return false;
  startTurn(id, label, false, true);
  return true;
};
window.addEventListener('astra-open-ai', () => {
  document.querySelector('[data-settings-target="pf-ai"]')?.click();
});
window.addEventListener('focus', () => { refreshPCMode().then(updateComposer); });
window.addEventListener('astra-open-chat', () => {
  document.querySelector('[data-tab="home"]')?.click();
  requestAnimationFrame(() => document.getElementById('chat-input-text')?.focus());
});
window.addEventListener('astra-open-pc', () => {
  selectTab('home');
  if (pc.active) return;
  get('chat-control-pc').click();
});
