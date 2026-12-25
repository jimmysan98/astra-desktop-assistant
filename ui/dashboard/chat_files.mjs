import { icon } from './home_ui.mjs';

const get = id => document.getElementById(id);
const jpeg = file => 'data:image/jpeg;base64,' + file.image;

function readFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(',')[1]);
    reader.onerror = () => reject(new Error('Не удалось прочитать файл.'));
    reader.readAsDataURL(file);
  });
}

export function initAttachments(bridge, changed, closeTools, toast) {
  const picker = get('chat-file-picker');
  const tray = get('chat-files');
  const info = get('file-info');
  const dialog = get('file-preview');
  const pane = document.querySelector('.conversation-main');
  const cloud = get('screen-cloud');
  const display = get('screen-display');
  const start = get('screen-start');
  const active = get('screen-active');
  const textOnly = () => profile?.provider === 'deepseek' && profile.model !== 'deepseek-flash';
  let timer;
  let revision = 0;
  // File contents and temporary handles never enter the serialized chat archive.
  const previews = new Map();
  let pending = [];
  let generation = 0;
  let busy = false;
  let profile;
  let offline = false;
  let drag = 0;

  function inspect(file) {
    get('preview-name').textContent = file.name;
    const image = dialog.querySelector('img');
    image.hidden = !file.image;
    if (file.image) image.src = jpeg(file);
    else image.removeAttribute('src');
    dialog.querySelector('p').textContent = file.note || (file.image && file.text ? 'Распознанный текст' : '');
    dialog.querySelector('pre').textContent = file.text;
    dialog.showModal();
    dialog.querySelector('.preview-body').scrollTop = 0;
  }
  dialog.querySelector('button').onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    dialog.querySelector('img').removeAttribute('src');
    dialog.querySelector('pre').textContent = '';
  });

  function card(file, draft) {
    const item = document.createElement('div');
    item.className = 'file-card';
    const open = document.createElement('button');
    open.type = 'button';
    open.title = 'Посмотреть ' + file.name;
    if (file.image) {
      const image = document.createElement('img');
      image.src = jpeg(file);
      image.alt = '';
      open.append(image);
    } else open.append(icon('document'));
    const name = document.createElement('span');
    name.textContent = file.name;
    open.append(name);
    open.onclick = () => inspect(file);
    item.append(open);
    if (draft) {
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = '×';
      remove.setAttribute('aria-label', 'Убрать ' + file.name);
      remove.disabled = busy;
      remove.onclick = () => {
        pending = pending.filter(f => f !== file);
        refresh();
      };
      item.append(remove);
    }
    return item;
  }

  function render(question, bubble) {
    const files = previews.get(question);
    if (!bubble || !files) return;
    const list = document.createElement('div');
    list.className = 'chat-files';
    list.append(...files.map(file => card(file, false)));
    bubble.querySelector('.chat-files')?.remove();
    bubble.prepend(list);
  }

  function refresh(status = '') {
    tray.hidden = !pending.length;
    tray.replaceChildren(...pending.map(file => card(file, true)));
    const local = offline || profile?.provider === 'none';
    const hint = local ? 'Локальное распознавание текста и объектов.' :
      textOnly() ? 'DeepSeek получит только текст файлов и фото, а также локальные описания объектов.' :
        'При отправке выбранная модель получит текст и изображения.';
    info.textContent = status || (pending.length ? hint + ' Нажмите на вложение для просмотра.' : '');
    info.hidden = !info.textContent;
    changed();
  }

  async function add(files, capture = false) {
    if (busy) return;
    if (!bridge()?.prepare_chat_file) return toast('Дождитесь подключения Астры.');
    closeTools();
    const current = generation;
    busy = true;
    try {
      for (const file of files) {
        if (current !== generation) return;
        if (pending.length >= 4) { toast('До четырёх вложений в одном сообщении.'); break; }
        if (file?.size > 8 * 1024 * 1024) { toast('Максимальный размер файла — 8 МБ.'); continue; }
        refresh(capture ? 'Делаю снимок экрана…' : 'Читаю ' + file.name + '…');
        const result = capture ? await bridge().capture_chat_screen() :
          await bridge().prepare_chat_file(file.name, await readFile(file));
        if (current !== generation) return;
        if (!result?.token) toast(result?.error || 'Не удалось прикрепить файл.');
        else {
          pending.push(result);
          if (result.note) toast(result.note);
        }
      }
    } catch {
      toast('Не удалось прочитать вложение.');
    } finally {
      if (current === generation) {
        busy = false;
        refresh();
        get('chat-input-text').focus();
      }
    }
  }

  function countdown(seconds) {
    clearInterval(timer);
    const end = Date.now() + seconds * 1000;
    function tick() {
      const left = Math.max(0, Math.ceil((end - Date.now()) / 1000));
      active.hidden = !left;
      start.hidden = Boolean(left) || !bridge()?.set_screen_mode;
      get('screen-time').textContent = Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0');
      if (!left) clearInterval(timer);
    }
    tick();
    if (seconds > 0) timer = setInterval(tick, 1000);
  }

  function showScreen(state) {
    offline = state.offline;
    cloud.checked = state.enabled;
    cloud.disabled = !profile || offline || profile.provider === 'none' || Boolean(state.error);
    const monitors = state.displays || [];
    display.hidden = !monitors.length || (monitors.length < 2 && !state.error);
    display.replaceChildren(...monitors.map(m => new Option(m.label, m.id, false,
      state.selected ? m.id === state.selected : m.primary)));
    if (state.error && monitors.length) {
      const prompt = new Option('Выберите экран заново', '', true, true);
      prompt.disabled = true;
      display.prepend(prompt);
      display.value = '';
    }
    const payload = textOnly() ? 'распознанный текст и локальное описание объектов без изображения' :
      'снимок всего монитора и распознанный текст';
    get('screen-label').textContent = textOnly() ? 'Отправлять модели текст и описание экрана' :
      'Отправлять снимки экрана выбранной модели';
    const notice = get('screen-notice');
    notice.hidden = !bridge()?.set_screen_mode;
    notice.textContent = '«Что на экране?» — один снимок. В режиме экрана Астра обновляет кадр при каждом вопросе без вложений в чате или голосом. ' +
      (state.enabled ? `Модель ${profile?.model || profile?.provider || 'в облаке'} получит вопрос, ${payload}. ` :
        'Текст и объекты распознаются на компьютере. ') +
      'Ручные снимки отправляются как файлы.';
    get('screen-summary').textContent = (display.selectedOptions[0]?.text.split(' · ')[0] || 'Основной монитор') +
      (state.enabled ? ' · В облако — ' + (textOnly() ? 'текст и описание' : 'кадр и текст') : ' · Локально');
    countdown(state.remaining || 0);
    if (state.error) toast(state.error);
  }

  async function refreshScreen(action) {
    const api = bridge();
    if (!api?.screen_status && !api?.screen_cloud_status) return;
    const request = ++revision;
    cloud.disabled = display.disabled = start.disabled = true;
    try {
      const state = action ? await action(api) :
        api.screen_status ? await api.screen_status() : await api.screen_cloud_status();
      if (request !== revision) return;
      showScreen(state);
      display.disabled = false;
      start.disabled = Boolean(state.error);
    } catch {
      if (request !== revision) return;
      cloud.checked = false;
      toast('Не удалось проверить настройки экрана.');
    }
  }
  display.onchange = () => refreshScreen(api => api.select_screen(display.value));
  start.onclick = async () => {
    await refreshScreen(api => api.set_screen_mode(true));
    if (!active.hidden) closeTools();
  };
  get('screen-stop').onclick = () => refreshScreen(api => api.set_screen_mode(false));
  window.addEventListener('astra-profile', async ({ detail }) => {
    profile = detail;
    await refreshScreen();
    if (!busy && pending.length) refresh();
  });
  cloud.onchange = () => refreshScreen(async api => {
    const enabled = await api.set_screen_cloud(cloud.checked);
    if (cloud.checked && !enabled) toast('Выберите облачную модель в настройках ИИ.');
    return api.screen_status ? api.screen_status() : {enabled, offline};
  });
  get('attach-files').onclick = () => picker.click();
  get('attach-screen').onclick = () => add([null], true);
  picker.onchange = () => {
    const files = Array.from(picker.files);
    picker.value = '';
    if (files.length) add(files);
  };
  pane.addEventListener('dragenter', event => {
    if (event.dataTransfer.types.includes('Files')) {
      event.preventDefault();
      drag++;
      pane.classList.add('drag-files');
    }
  });
  pane.addEventListener('dragover', event => {
    if (event.dataTransfer.types.includes('Files')) event.preventDefault();
  });
  pane.addEventListener('dragleave', () => {
    if (drag && !--drag) pane.classList.remove('drag-files');
  });
  pane.addEventListener('drop', event => {
    event.preventDefault();
    drag = 0;
    pane.classList.remove('drag-files');
    if (event.dataTransfer.files.length) add([...event.dataTransfer.files]);
  });
  document.addEventListener('paste', event => {
    if (pane.getClientRects().length && event.clipboardData?.files.length) {
      event.preventDefault();
      add([...event.clipboardData.files]);
    }
  });

  return {
    get busy() { return busy; },
    get files() { return pending; },
    render,
    refreshScreen,
    show(question, files, row) {
      previews.set(question, [...files]);
      if (previews.size > 12) previews.delete(previews.keys().next().value);
      render(question, row?.querySelector('.chat-bubble'));
    },
    reset() {
      revision++;
      countdown(0);
      start.hidden = true;
      generation++;
      previews.clear();
      pending = [];
      busy = false;
      dialog.close();
      refresh();
    },
    async send(id, text, mode, chat) {
      const current = generation;
      busy = true;
      refresh('Отправляю вложения…');
      try {
        const result = await bridge().send_chat_files(id, text, mode, pending.map(f => f.token), chat);
        if (current === generation && result?.queued) pending = [];
        return result;
      } catch { return null; }
      finally {
        if (current === generation) {
          busy = false;
          refresh();
        }
      }
    },
  };
}
