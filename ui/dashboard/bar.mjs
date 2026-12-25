import { onPywebviewReady } from '../shared/ws_client.mjs';

const get = id => document.getElementById(id);
const input = get('request');
const mic = get('microphone');
const options = get('options');
function resizePrompt() {
  input.placeholder = innerWidth < 450 ? 'Что сделать?' : 'Что сделать в приложении?';
}
resizePrompt();
window.addEventListener('resize', resizePrompt);
const copy = {
  direct: 'Астра сама находит активное или названное приложение. Движение мыши, нажатие клавиши или Esc прервёт работу.',
  background: 'Астра использует свой указатель в другом окне. Оставьте его видимым. Переход в это окно или Esc остановит ввод.',
  review: 'Астра откроет чат, чтобы вы могли выбрать окно и проверить действия перед выполнением.',
};
let api;
let state = { ready: false, version: -1, mode: 'direct' };
let sending = null;
let micBusy = false;
let error = '';
let staleStop = false;
let protectSendUntil = 0;
let revision;
let lastNoteHeight = 0;

function syncPermission(permission) {
  if (permission?.revision === revision) return;
  revision = permission?.revision;
  const shown = Boolean(permission);
  // Keep window titles and quoted text out of markup and reveal direction controls.
  const visible = text => (text || '').replace(/[\p{Cf}\x00-\x09\x0b-\x1f]/gu,
    c => '[U+' + c.codePointAt(0).toString(16).toUpperCase().padStart(4, '0') + ']');
  get('notice').textContent = visible(permission?.notice);
  get('details').textContent = visible(permission?.details);
  get('remember').checked = false;
  get('allow').textContent = 'Разрешить один раз';
  get('allow').disabled = get('deny').disabled = false;
  get('permission').hidden = !shown;
  options.disabled = shown;
  if (shown) {
    get('settings').hidden = true;
    options.setAttribute('aria-expanded', 'false');
    document.querySelector('.scope').scrollTop = 0;
  }
  holdPosition();
}

get('remember').onchange = () => {
  get('allow').textContent = get('remember').checked ? 'Разрешить и запомнить' : 'Разрешить один раз';
};
async function decide(choice) {
  if (!state.permission) return;
  const request = revision;
  get('allow').disabled = get('deny').disabled = true;
  try {
    if (await api.resolve_permission(request, choice)) return;
  } catch {}
  if (revision === request) {
    get('allow').disabled = get('deny').disabled = false;
    fail('Не удалось подтвердить. Повторите команду.');
  }
}
get('deny').onclick = () => decide('deny');
get('allow').onclick = event => {
  if (event.isTrusted) decide(get('remember').checked ? 'remember' : 'once');
};

function paint() {
  const busy = Boolean(sending || state.active);
  const mode = document.querySelector('[data-mode="' + state.mode + '"]');
  get('bar').dataset.busy = String(Boolean(busy));
  get('avatar').title = state.kujira ? 'Показать аватар · Kujira' : 'Показать аватар';
  get('bar').style.setProperty('--level', state.mic ? String(state.level) : '0');
  const idle = !state.ready ? 'Запускаю Астру…' : state.mic
    ? (state.hands_free && !state.wake_only
        ? 'Слушаю · Говорите команду · Esc — стоп'
        : 'Слушаю · «' + state.wake + ', …»')
    : state.mode === 'review' ? 'Проверка в чате · Ctrl + Alt + A'
    : state.mode === 'background' ? 'Своя мышь и клавиатура · Esc — стоп'
    : 'Активное приложение · Ctrl + Alt + A';
  const text = error || (sending ? 'Выполняю…' : state.message) || idle;
  const statusEl = get('status');
  statusEl.textContent = text;
  statusEl.title = text;
  const longMsg = Boolean(
    text && text !== idle
    && (text.length > 56 || text.includes('\n'))
    && get('settings').hidden
    && get('permission').hidden
  );
  get('bar').dataset.long = String(longMsg);
  if (api?.note_height) {
    const needed = longMsg ? Math.min(84, Math.max(22, Math.ceil(statusEl.scrollHeight - 20))) : 0;
    if (needed !== lastNoteHeight) {
      lastNoteHeight = needed;
      api.note_height(needed).catch(() => {});
    }
  }
  get('send').hidden = staleStop || Boolean(busy);
  get('send').disabled = !state.ready || busy || !input.value.trim();
  get('stop').hidden = !busy && !staleStop;
  mic.disabled = micBusy || !state.ready;
  mic.setAttribute('aria-pressed', String(Boolean(state.mic)));
  mic.title = state.mic ? 'Выключить микрофон' : 'Включить микрофон';
  mic.setAttribute('aria-label', mic.title);
  get('mode').textContent = mode.textContent;
  get('explanation').textContent = copy[state.mode];
  for (const button of document.querySelectorAll('[data-mode]')) {
    button.setAttribute('aria-pressed', String(button === mode));
    button.disabled = Boolean(busy);
  }
  get('model').textContent = !state.model ? 'Локальные команды' :
    state.model + (state.cloud ? ' · Доступ разрешён' : ' · По запросу');
  get('model').title = get('model').textContent;
  get('forget').hidden = !state.cloud;
  get('example').disabled = Boolean(busy);
  const wakeOnly = get('wake-only');
  if (wakeOnly) {
    wakeOnly.checked = Boolean(state.wake_only);
    wakeOnly.disabled = Boolean(busy || !state.ready);
  }
}

function update(next) {
  if (!next || !Object.hasOwn(copy, next.mode) || next.version < state.version) return;
  if (state.active && !next.active) protectSendUntil = performance.now() + 1500;
  if (next.active !== state.active || next.message !== state.message) error = '';
  state = next;
  syncPermission(next.permission);
  paint();
}

function fail(message = 'Чат недоступен. Проверьте подключение Астры.') {
  error = message;
  paint();
}

async function expand(show) {
  if (!api || state.permission || show === !get('settings').hidden) return;
  get('settings').hidden = !show;
  options.setAttribute('aria-expanded', String(show));
  holdPosition();
  try {
    await api.expand(show);
    if (show) update(await api.state());
  } catch { fail(); }
}

async function submit(event) {
  event.preventDefault();
  const text = input.value.trim();
  if (!text || !state.ready || state.active || sending) return;
  const pending = sending = { cancelled: false };
  error = '';
  paint();
  try {
    await expand(false);
    // The native resize is asynchronous. Esc or close during it must not
    // leave a command waiting to be submitted after the stop has completed.
    if (pending.cancelled) return;
    const result = await api.submit(text);
    if (!result?.queued) return fail(result?.error);
    if (input.value.trim() === text) input.value = '';
  } catch { fail(); }
  finally {
    sending = null;
    holdPosition();
    paint();
  }
}

async function stop() {
  if (sending) sending.cancelled = true;
  try { await api.stop(); }
  catch { fail('Нажмите Esc для остановки.'); }
}

async function hide() {
  if (!api) return;
  if (sending) sending.cancelled = true;
  await expand(false);
  try { await api.hide(); } catch { fail(); }
}

async function change(fn) {
  try {
    if (!await fn()) return fail('Не удалось сохранить настройку.');
    error = '';
    update(await api.state());
  } catch { fail(); }
}

function open(settings) {
  expand(false);
  if (api) api.open_chat(settings).catch(() => fail());
}

get('command').onsubmit = submit;
input.oninput = () => { error = ''; protectSendUntil = 0; paint(); };
get('send').onclick = event => {
  // Esc or movement can end the task just before a physical click lands
  // where Stop used to be. Enter and freshly edited text are intentional.
  if (event.detail && performance.now() < protectSendUntil) event.preventDefault();
  protectSendUntil = 0;
};
// An intervention can complete before the click reaches the WebView.
// Keep the Stop button under the pointer until that click is over.
get('stop').onpointerdown = () => { staleStop = true; };
get('stop').onclick = stop;
function releaseStop() {
  if (staleStop) setTimeout(() => { staleStop = false; paint(); }, 0);
}
for (const event of ['pointerup', 'pointercancel', 'blur']) window.addEventListener(event, releaseStop);
get('hide').onclick = hide;
get('chat').onclick = () => open(false);
get('avatar').onclick = get('show-avatar').onclick = async () => {
  await expand(false);
  try { if (!await api.show_avatar()) fail('Аватар ещё загружается.'); }
  catch { fail('Не удалось показать аватар.'); }
};
get('ai').onclick = () => open(true);
get('forget').onclick = () => change(() => api.forget_model());
get('example').onclick = async () => {
  if (!input.value.trim()) input.value = 'Открой Блокнот и напечатай «План на сегодня»';
  await expand(false);
  input.focus();
  holdPosition();
  paint();
};
options.onclick = () => expand(get('settings').hidden);
for (const button of document.querySelectorAll('[data-mode]')) {
  button.onclick = () => change(() => api.set_mode(button.dataset.mode));
}
const wakeOnlyInput = get('wake-only');
if (wakeOnlyInput) {
  wakeOnlyInput.onchange = () => {
    const next = wakeOnlyInput.checked;
    change(() => api.set_wake_only?.(next));
  };
}
mic.onclick = async event => {
  if (micBusy || !api || (!state.mic && !event.isTrusted)) return;
  micBusy = true;
  error = '';
  paint();
  try {
    const result = await api.microphone(!state.mic);
    if (result?.error) return fail(result.error);
    update(result);
  } catch { fail(); }
  finally { micBusy = false; paint(); }
};
window.addEventListener('keydown', event => {
  if (event.isComposing || event.repeat || event.key !== 'Escape') return;
  event.preventDefault();
  if (sending || state.active) stop();
  else if (!get('settings').hidden) expand(false);
  else hide();
});
window.astraBar = { update, focus: () => {
  expand(false);
  input.focus();
  holdPosition();
} };
// Keep a walking character still while the user reaches for a control or
// composes a request. The panel and avatar have separate native focus.
let held = false;
function holdPosition() {
  const next = !document.hidden && (get('bar').matches(':hover') ||
    (document.hasFocus() && (input.value.length > 0 || !get('settings').hidden)));
  if (held === next || !api?.hold) return;
  held = next;
  api.hold(next).catch(() => {});
}
for (const event of ['pointerenter', 'pointerleave']) get('bar').addEventListener(event, holdPosition);
for (const event of ['focus', 'blur', 'input']) window.addEventListener(event, holdPosition);
document.addEventListener('visibilitychange', holdPosition);
onPywebviewReady(async bridge => {
  api = bridge;
  try {
    update(await api.state());
    input.focus();
  } catch { fail(); }
});
