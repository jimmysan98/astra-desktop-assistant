import { icon } from './home_ui.mjs';
import { isExecutablePath, isWebUrl } from './action_targets.mjs';

const get = id => document.getElementById(id);
const actions = {
  steam: { label: 'ID игры в Steam', placeholder: 'Например, 570', icon: 'game', title: 'Игра Steam' },
  url: { label: 'Адрес сайта', placeholder: 'https://example.com', icon: 'globe', title: 'Сайт' },
  app: { label: 'Путь к программе', placeholder: 'C:\\Программы\\Приложение.exe', icon: 'desktop', title: 'Программа' },
  say: { label: 'Текст для озвучки', placeholder: 'Готова, можем начинать.', icon: 'wave', title: 'Озвучка' },
};
const replies = { steam: 'Сейчас открою игру.', app: 'Сейчас запущу программу.', url: 'Сейчас открою сайт.' };

const presets = [
  ['Хочу играть', 'steam', '570', 'Dota 2 · Steam'],
  ['Открой видео', 'url', 'https://www.youtube.com/', 'YouTube'],
  ['Включи музыку', 'url', 'https://music.yandex.ru/', 'Яндекс Музыка'],
  ['Открой почту', 'url', 'https://mail.google.com/', 'Gmail'],
  ['Запусти редактор', 'app', '', 'Выберите программу'],
  ['Пора за работу', 'say', 'Давай начнём с самого важного.', 'Голосовое сообщение'],
];
const fold = text => text.toLocaleLowerCase('ru-RU').replaceAll('ё', 'е').replace(/\s+/g, ' ').replace(/^[ .!]+|[ .!]+$/g, '');

function targetError(action, value) {
  if (!value || value.includes('\0')) return 'Заполните поле «' + actions[action].label + '».';
  if (value.length > 1024) return 'Допустимо до 1024 символов.';
  if (action === 'steam' && !/^[1-9][0-9]{0,9}$/.test(value)) return 'Введите от 1 до 10 цифр без нуля в начале.';
  if (action === 'app' && !isExecutablePath(value)) return 'Нужен полный путь к локальному файлу .exe без аргументов.';
  if (action === 'url' && !isWebUrl(value)) return 'Укажите адрес HTTP или HTTPS без логина, пароля и пробелов.';
  return '';
}

function confirmAction(title, message, verb, proceed) {
  const dialog = get('command-confirm');
  if (dialog.open) return;
  // This confirmation also guards a link from Workshop while Commands is hidden.
  if (dialog.parentElement !== document.body) document.body.append(dialog);
  get('command-confirm-heading').textContent = title;
  get('command-confirm-message').textContent = message;
  get('command-confirm-ok').textContent = verb;
  dialog.returnValue = 'cancel';
  // The browser queues "close" events. Read the actual submitter before a
  // subsequent confirmation can reuse this dialog.
  const form = dialog.querySelector('form');
  form.onsubmit = event => {
    event.preventDefault();
    const value = event.submitter?.value || 'cancel';
    form.onsubmit = null;
    dialog.close(value);
    if (value === 'ok') proceed();
  };
  dialog.oncancel = () => { form.onsubmit = null; };
  dialog.showModal();
}

export function initCommands() {
  const list = get('command-list');
  const form = get('command-form');
  const fields = get('command-fields');
  const add = get('command-new');
  const copy = get('command-copy');
  const retry = get('command-retry');
  const filters = get('tab-flows').querySelector('.command-filters');
  const remove = get('command-delete');
  const undo = get('command-undo');
  const discard = get('command-discard');
  const run = get('command-run');
  const browse = get('command-browse');
  const presetButton = get('command-presets');
  const presetDialog = get('command-presets-dialog');
  const state = get('command-feedback');
  const phrase = get('command-phrase');
  const action = get('command-action');
  let target = get('command-target');
  const enabled = get('command-enabled');
  const announce = get('command-announce');
  const reply = get('command-reply');
  const search = get('command-search');
  let api;
  let commands = [];
  let selected = -1;
  let loaded = false;
  let busy = false;
  let deleted = null;
  let wakeName = 'Астра', wakeOnly = false;
  let playing = null;
  let filter = 'all';
  let previousAction = action.value;
  const targets = new Map();
  const emptyCommand = { phrase: '', action: 'say', target: '', enabled: true };

  for (const [value, definition] of Object.entries(actions)) {
    const label = document.createElement('label');
    const radio = document.createElement('input');
    radio.type = 'radio';
    radio.name = 'command-action-choice';
    radio.value = value;
    radio.addEventListener('change', () => {
      if (!radio.checked) return;
      action.value = value;
      action.dispatchEvent(new Event('change'));
    });
    label.append(radio, icon(definition.icon), definition.title);
    get('command-actions').append(label);
  }

  function draft() {
    const row = { phrase: phrase.value.trim(), action: action.value, target: target.value.trim(), enabled: enabled.checked };
    if (row.action !== 'say') {
      if (!announce.checked) row.reply = '';
      else if (reply.value.trim()) row.reply = reply.value.trim();
    }
    return row;
  }

  function dirty() {
    const saved = commands[selected] || emptyCommand;
    const row = draft();
    return saved.reply !== row.reply || Object.entries(row).some(([key, value]) => saved[key] !== value);
  }

  function showReply() {
    get('command-before').hidden = action.value === 'say';
    reply.disabled = !announce.checked;
    reply.placeholder = replies[action.value] || '';
  }

  function nameTarget() {
    const definition = actions[action.value];
    const multiline = action.value === 'say';
    if (multiline !== (target.tagName === 'TEXTAREA')) {
      const field = document.createElement(multiline ? 'textarea' : 'input');
      for (const attr of ['id', 'class', 'maxlength', 'autocomplete', 'aria-describedby', 'required']) {
        field.setAttribute(attr, target.getAttribute(attr));
      }
      if (multiline) field.rows = 2;
      target.replaceWith(field);
      target = field;
    }
    for (const radio of get('command-actions').querySelectorAll('input')) radio.checked = radio.value === action.value;
    get('command-target-label').textContent = definition.label;
    target.placeholder = definition.placeholder;
    target.spellcheck = multiline;
    target.inputMode = action.value === 'steam' ? 'numeric' : action.value === 'url' ? 'url' : 'text';
    browse.hidden = action.value !== 'app' || !api?.choose_command_file;
    showReply();
    previousAction = action.value;
  }

  function showError(field, message) {
    const feedback = get(field.id + '-error');
    feedback.textContent = message;
    feedback.hidden = !message;
    if (message) field.setAttribute('aria-invalid', 'true');
    else field.removeAttribute('aria-invalid');
  }

  function phraseError(value) {
    if (!fold(value)) return 'Укажите фразу, по которой Астра узнает команду.';
    if (fold(value).length > 100) return 'Сократите фразу до 100 символов.';
    if (commands.some((item, i) => i !== selected && fold(item.phrase) === fold(value))) {
      return 'Эта фраза уже используется. Выберите другую.';
    }
    return '';
  }

  function note(message = '', failed = false) {
    state.textContent = message;
    state.dataset.tone = failed ? 'error' : '';
  }

  function hint() {
    if (dirty()) return 'Есть несохранённые изменения';
    if (!commands[selected]) return 'Укажите фразу и выберите действие';
    if (!enabled.checked) return 'Команда выключена';
    return 'Скажите «' + (wakeOnly || action.value !== 'say' ? wakeName + ', ' : '') + phrase.value.trim() + '»';
  }

  function renderList() {
    const query = fold(search.value);
    const rows = commands.flatMap((command, i) => {
      const definition = actions[command.action];
      if (filter !== 'all' && command.enabled !== (filter === 'on')) return [];
      if (query && !fold(command.phrase + ' ' + definition.title + ' ' + command.target).includes(query)) return [];
      const item = document.createElement('li');
      const button = document.createElement('button');
      button.className = 'command-item';
      button.type = 'button';
      button.dataset.commandIndex = String(i);
      button.dataset.action = command.action;
      button.dataset.enabled = String(command.enabled);
      button.disabled = busy;
      if (i === selected) button.setAttribute('aria-current', 'true');
      const label = document.createElement('span');
      const name = document.createElement('strong');
      name.textContent = command.phrase;
      const status = document.createElement('small');
      status.textContent = definition.title + (command.enabled ? '' : ' · Выкл.');
      label.append(name, status);
      const marker = document.createElement('i');
      marker.setAttribute('aria-hidden', 'true');
      button.title = command.phrase;
      button.append(icon(definition.icon), label, marker);
      item.append(button);
      return [item];
    });
    list.replaceChildren(...rows);
    const empty = get('command-empty');
    empty.hidden = Boolean(rows.length);
    get('command-count').textContent = loaded ? (query || filter !== 'all' ? rows.length + ' / ' : '') + commands.length : '';
    if (!rows.length) empty.textContent = !loaded ? 'Ожидание подключения…' : commands.length ? 'Подходящих команд нет.' : 'Создайте команду или выберите готовую.';
  }

  function setFilter(value) {
    filter = value;
    for (const button of filters.children) button.setAttribute('aria-pressed', String(button.dataset.filter === value));
    renderList();
  }

  function renderAvailability() {
    const editable = loaded && !busy && Boolean(api?.save_commands);
    add.disabled = presetButton.disabled = fields.disabled = !editable;
    const modified = dirty();
    get('command-length').textContent = phrase.value.length + ' / 100';
    get('command-enabled-label').textContent = enabled.checked ? 'Включена' : 'Выключена';
    get('command-save').disabled = !editable || !modified;
    copy.disabled = !editable || modified;
    copy.title = modified ? 'Сначала сохраните изменения' : 'Создать копию';
    discard.hidden = !modified;
    discard.disabled = !editable;
    undo.hidden = !deleted || modified;
    undo.disabled = !editable;
    run.disabled = !api?.run_command || !commands[selected]?.enabled || modified || busy;
    run.title = modified ? 'Сначала сохраните изменения' : !enabled.checked ? 'Сначала включите команду' : 'Запустить сохранённую команду';
    for (const row of list.querySelectorAll('button')) row.disabled = busy;
  }

  function select(index, focus = false, draftRow) {
    selected = index;
    const row = draftRow || commands[index] || emptyCommand;
    phrase.value = row.phrase;
    action.value = row.action;
    targets.clear();
    reply.value = row.reply || '';
    announce.checked = row.reply !== '';
    nameTarget();
    target.value = row.target;
    enabled.checked = row.enabled;
    remove.hidden = copy.hidden = index < 0;
    get('command-heading').textContent = index < 0 ? 'Новая команда' : 'Редактор команды';
    showError(phrase, '');
    showError(target, '');
    note(hint());
    renderList();
    renderAvailability();
    if (focus) {
      phrase.focus();
      phrase.select();
    }
  }

  function guardChanges(proceed) {
    if (busy) return;
    if (!dirty()) return proceed();
    confirmAction('Сбросить изменения?', 'Несохранённая правка текущей команды будет потеряна.', 'Сбросить', proceed);
  }

  async function open() {
    if (loaded || busy || !api?.get_commands) return;
    busy = true;
    retry.hidden = true;
    note('Загрузка команд…');
    try {
      const data = await api.get_commands();
      if (!Array.isArray(data)) throw new Error(data?.error || 'Не удалось загрузить команды.');
      if (data.some(row => typeof row?.phrase !== 'string' || typeof row.target !== 'string' ||
        typeof row.enabled !== 'boolean' || !Object.hasOwn(actions, row.action))) {
        throw new Error('Приложение вернуло неподдерживаемый формат команд.');
      }
      commands = data;
      loaded = true;
      select(commands.length ? 0 : -1);
    } catch (error) {
      note(error?.message || 'Не удалось загрузить команды.', true);
      get('command-empty').textContent = 'Список команд недоступен.';
      retry.hidden = false;
    } finally {
      busy = false;
      renderAvailability();
    }
  }

  async function save(next, index, message, restore = null) {
    if (busy || !api?.save_commands) return;
    busy = true;
    renderAvailability();
    note('Сохранение…');
    try {
      const result = await api.save_commands(next);
      if (result?.ok !== true) throw new Error(result?.error || 'Не удалось сохранить команды.');
      commands = next;
      deleted = restore;
      search.value = '';
      setFilter('all');
      select(index);
      list.querySelector('[aria-current="true"]')?.scrollIntoView({ block: 'nearest' });
      note(message);
    } catch (error) {
      note(error?.message || 'Не удалось сохранить команды.', true);
    } finally {
      busy = false;
      renderAvailability();
    }
  }

  async function runSaved(row) {
    if (busy || row !== commands[selected] || !row.enabled || dirty() || !api?.run_command) return;
    busy = true;
    renderAvailability();
    note('Запуск…');
    try {
      const result = await api.run_command(row.phrase, row.action !== 'say' && row.reply !== '');
      if (result?.ok !== true) throw new Error(result?.error || 'Не удалось выполнить команду.');
      playing = result.id ? { id: result.id, row, warning: '' } : null;
      note(result.message || 'Команда запущена.');
    } catch (error) {
      note(error?.message || 'Не удалось выполнить команду.', true);
    } finally {
      busy = false;
      renderAvailability();
    }
  }

  function edited(event) {
    if (event?.target === phrase && phrase.hasAttribute('aria-invalid')) showError(phrase, phraseError(phrase.value));
    if (event?.target === target && target.hasAttribute('aria-invalid')) showError(target, targetError(action.value, target.value.trim()));
    renderAvailability();
    note(hint());
  }

  window.addEventListener('astra-profile', ({ detail }) => {
    wakeName = detail?.wake_name || 'Астра';
    wakeOnly = Boolean(detail?.wake_only);
    if (loaded && !busy && !dirty()) note(hint());
  });

  run.addEventListener('click', () => {
    const row = commands[selected];
    if (!row?.enabled || dirty()) return;
    const detail = row.action === 'steam' ? 'Steam · ID ' + row.target : row.target;
    confirmAction('Запустить «' + row.phrase + '»?', detail, 'Запустить', () => runSaved(row));
  });
  browse.addEventListener('click', async () => {
    if (busy || !api?.choose_command_file) return;
    busy = true;
    renderAvailability();
    try {
      const file = await api.choose_command_file();
      if (typeof file === 'string' && file) {
        target.value = file;
        showError(target, targetError(action.value, file));
        note(hint());
      }
    } catch {
      note('Не удалось выбрать файл программы.', true);
    } finally {
      busy = false;
      renderAvailability();
      target.focus();
    }
  });

  for (const [phrase, action, target, title] of presets) {
    const button = document.createElement('button');
    button.type = 'button';
    const label = document.createElement('strong');
    label.textContent = phrase;
    const description = document.createElement('small');
    description.textContent = title;
    button.append(icon(actions[action].icon), label, description);
    button.addEventListener('click', () => {
      presetDialog.close();
      guardChanges(() => {
        const existing = commands.findIndex(row => fold(row.phrase) === fold(phrase));
        if (existing >= 0) {
          search.value = '';
          setFilter('all');
          select(existing, true);
          note('Фраза уже используется. Открыта сохранённая команда.');
        } else {
          select(-1, true, { phrase, action, target, enabled: true });
          if (!target) (browse.hidden ? get('command-target') : browse).focus();
        }
      });
    });
    get('command-presets-grid').append(button);
  }
  presetButton.addEventListener('click', () => presetDialog.showModal());
  add.addEventListener('click', () => guardChanges(() => select(-1, true)));
  copy.addEventListener('click', () => {
    if (!commands[selected] || busy || dirty()) return;
    const row = commands[selected];
    let name;
    let i = 1;
    do {
      const suffix = ' копия' + (i > 1 ? ' ' + i : '');
      name = row.phrase.slice(0, 100 - suffix.length).trimEnd() + suffix;
      i++;
    } while (phraseError(name) || fold(name) === fold(row.phrase));
    select(-1, true, { ...row, phrase: name });
  });
  retry.addEventListener('click', open);
  filters.addEventListener('click', event => {
    if (event.target.dataset.filter) setFilter(event.target.dataset.filter);
  });
  discard.addEventListener('click', () => select(selected, true));
  search.addEventListener('input', renderList);
  form.addEventListener('input', edited);
  announce.addEventListener('change', showReply);
  action.addEventListener('change', () => {
    if (action.value === previousAction) return;
    targets.set(previousAction, target.value);
    nameTarget();
    target.value = targets.get(action.value) || '';
    showError(target, '');
    edited();
  });
  list.addEventListener('click', event => {
    const button = event.target.closest('[data-command-index]');
    if (button && Number(button.dataset.commandIndex) !== selected) guardChanges(() => {
      select(Number(button.dataset.commandIndex));
      list.querySelector('[aria-current="true"]')?.focus();
    });
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (!loaded || busy || !dirty()) return;
    const row = draft();
    const invalidPhrase = phraseError(row.phrase);
    const invalidTarget = targetError(row.action, row.target);
    showError(phrase, invalidPhrase);
    showError(target, invalidTarget);
    if (invalidPhrase || invalidTarget) {
      (invalidPhrase ? phrase : target).focus();
      return;
    }
    if (selected < 0 && commands.length >= 200) {
      note('Можно сохранить до 200 команд. Удалите ненужную и повторите попытку.', true);
      return;
    }
    const next = [...commands];
    const index = selected < 0 ? next.length : selected;
    next[index] = row;
    save(next, index, 'Команда сохранена.');
  });
  remove.addEventListener('click', () => {
    if (selected < 0 || busy) return;
    const message = dirty() ? 'Несохранённые изменения тоже будут потеряны.' : 'Команда исчезнет из списка и перестанет работать.';
    confirmAction('Удалить «' + commands[selected].phrase + '»?', message, 'Удалить', () => {
      const next = commands.filter((_, index) => index !== selected);
      save(next, Math.min(selected, next.length - 1), 'Команда удалена.', { commands, selected });
    });
  });
  undo.addEventListener('click', () => {
    if (deleted && !dirty()) save(deleted.commands, deleted.selected, 'Команда восстановлена.');
  });
  document.addEventListener('keydown', event => {
    if (!get('tab-flows').classList.contains('active') || document.querySelector('dialog[open]')) return;
    if ((event.ctrlKey || event.metaKey) && event.code === 'KeyS') {
      event.preventDefault();
      if (!fields.disabled) form.requestSubmit();
    }
  });
  return { receive(message) {
    if (!playing || playing.id !== message.id) return false;
    if (message.type === 'warning') playing.warning = message.message;
    if (message.type === 'voice.done' || message.type === 'error') {
      const error = message.type === 'error' ? message.message : playing.warning;
      if (commands[selected] === playing.row && !dirty()) {
        note(message.cancelled ? 'Запуск отменён.' : error || 'Команда выполнена.', Boolean(error));
      }
      playing = null;
    }
    return true;
  }, connect(bridge) {
    api = bridge;
    if (!api?.get_commands) note('Редактор команд недоступен.', true);
  }, open, guardNavigation(proceed) {
    if (!loaded) return proceed();
    guardChanges(() => {
      if (dirty()) select(selected);
      proceed();
    });
  } };
}
