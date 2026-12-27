import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { initPC, isPCRequest } from '../ui/dashboard/pc_control.mjs';

test('isPCRequest recognizes new user voice commands without hijacking chat', () => {
  for (const line of [
    'Открой Калькулятор и вычисли в нём 17 умножить на 23',
    'Открой сайт example.com в браузере',
    'Найди на YouTube видео о космосе. Покажи результаты поиска, не запускай видео',
    'Астра, закрой калькулятор',
    'Включи режим сразу',
    'Переключи на режим с проверкой',
    'В текущей пустой вкладке Блокнота напиши: Привет, Astra!',
    'В этой пустой вкладке Блокнота напечатай: Тест',
    'В новой вкладке Блокнота добавь вторую строку: Тест',
    'В открытой вкладке Блокнота замени текст на Новый',
    'В текущей вкладке браузера обнови страницу',
  ]) {
    assert.equal(isPCRequest(line), true, line);
  }
  for (const chat of [
    'Сколько будет 17 умножить на 23?',
    'Расскажи про космос',
    'Открой сайт example.com?',
    'Закрой дверь',
    'Включи режим энергосбережения',
    'Что написано в текущей пустой вкладке Блокнота?',
    'Не пиши в пустой вкладке Блокнота',
  ]) {
    assert.equal(isPCRequest(chat), false, chat);
  }
});

function createFakeDOM() {
  const elements = new Map();
  function makeEl(id = '', tag = 'div') {
    const attrs = new Map();
    const classes = new Set();
    const children = [];
    const el = {
      id,
      tagName: tag.toUpperCase(),
      textContent: '',
      value: '',
      hidden: false,
      disabled: false,
      checked: false,
      open: false,
      scrollTop: 0,
      scrollLeft: 0,
      scrollHeight: 100,
      clientHeight: 100,
      clientWidth: 100,
      naturalWidth: 100,
      naturalHeight: 100,
      style: {},
      options: [],
      get selectedOptions() {
        return el.options.filter(o => o.value === el.value);
      },
      classList: {
        toggle(name, force) {
          if (force === undefined ? !classes.has(name) : Boolean(force)) classes.add(name);
          else classes.delete(name);
        },
        contains: name => classes.has(name),
      },
      setAttribute(k, v) { attrs.set(k, String(v)); },
      removeAttribute(k) { attrs.delete(k); },
      toggleAttribute(k, force) {
        if (force === undefined ? !attrs.has(k) : Boolean(force)) attrs.set(k, '');
        else attrs.delete(k);
      },
      replaceChildren() {
        children.length = 0;
        el.options.length = 0;
      },
      append(...nodes) { children.push(...nodes); },
      add(opt) {
        el.options.push(opt);
        if (el.options.length === 1) el.value = opt.value;
      },
      closest() { return makeEl(id + '-wrap'); },
      querySelector(sel) {
        const key = `${id}:${sel}`;
        if (!elements.has(key)) elements.set(key, makeEl(key, sel));
        return elements.get(key);
      },
      querySelectorAll() { return []; },
      showModal() { el.open = true; },
      close() { el.open = false; },
    };
    return el;
  }
  const getEl = id => {
    if (!elements.has(id)) elements.set(id, makeEl(id));
    return elements.get(id);
  };
  return { getEl, makeEl };
}

test('initPC dismiss ignores foreign tokens, closes matching review, and reopens without stop()', async () => {
  const { getEl, makeEl } = createFakeDOM();
  const prevWindow = globalThis.window;
  const prevDocument = globalThis.document;
  const prevOption = globalThis.Option;
  const prevResizeObserver = globalThis.ResizeObserver;

  globalThis.window = { addEventListener() {} };
  globalThis.document = {
    getElementById: getEl,
    createElement: tag => makeEl('', tag),
  };
  globalThis.Option = class {
    constructor(text, value) {
      this.textContent = text;
      this.value = value;
    }
  };
  globalThis.ResizeObserver = class {
    observe() {}
  };

  let stopCalls = 0;
  const toasts = [];
  const bridge = {
    resolve_pc_review: async () => true,
    stop_pc_control: async () => { stopCalls += 1; },
  };
  const pc = initPC(() => bridge, msg => toasts.push(msg));
  const dialog = getEl('pc-review');
  const select = getEl('pc-window');

  try {
    const token1 = 'a'.repeat(32);
    const foreign = 'b'.repeat(32);
    const token2 = 'c'.repeat(32);

    await pc.review({
      id: 'turn-1',
      token: token1,
      windows: ['Блокнот'],
      description: 'Проверка 1',
      preview: false,
    });
    assert.equal(dialog.open, true);
    assert.equal(pc.active, 'turn-1');
    assert.equal(stopCalls, 0);

    // Foreign token must NOT dismiss the open review.
    pc.dismiss(foreign);
    assert.equal(dialog.open, true);
    assert.equal(pc.active, 'turn-1');
    assert.equal(stopCalls, 0);

    // Matching token closes dialog without triggering stop_pc_control.
    pc.dismiss(token1);
    assert.equal(dialog.open, false);
    assert.equal(stopCalls, 0);

    // Opening a second review immediately afterward succeeds without spurious stop().
    await pc.review({
      id: 'turn-2',
      token: token2,
      windows: ['Окно 1', 'Окно 2'],
      suggestedIndex: 1,
      description: 'Проверка 2',
      preview: false,
    });
    assert.equal(dialog.open, true);
    assert.equal(pc.active, 'turn-2');
    assert.equal(select.value, '1');
    assert.equal(stopCalls, 0);
    pc.dismiss(token2);
    bridge.resolve_pc_review = async () => false;
    bridge.pc_review_pending = async token => token !== token1;
    await pc.review({
      id: 'voice-click', token: token1, windows: ['Блокнот'], description: 'Проверка',
      preview: false, voiceApproval: true,
    });
    getEl('pc-allow').onclick({ isTrusted: true, detail: 0 });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(dialog.open, false);
    assert.equal(stopCalls, 0);
    assert.equal(pc.active, 'voice-click');
    assert.deepEqual(toasts, []);
  } finally {
    globalThis.window = prevWindow;
    globalThis.document = prevDocument;
    globalThis.Option = prevOption;
    globalThis.ResizeObserver = prevResizeObserver;
  }
});

test('dashboard.js handles pc.review.done by dismissing the matching token', () => {
  const src = readFileSync(new URL('../ui/dashboard/dashboard.js', import.meta.url), 'utf8');
  assert.match(src, /type === 'pc\.review\.done'/);
  assert.match(src, /else if \(type === 'pc\.review\.done'\) pc\.dismiss\?\.\(message\.token\)/);
});
