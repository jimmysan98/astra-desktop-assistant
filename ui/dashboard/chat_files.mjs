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
    dialog.querySelector('p').textContent = file.note || (file.image ? 'Распознанный текст' : '');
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
    const hint = local ? 'Локальный просмотр и распознавание текста.' :
      profile?.provider === 'deepseek' ? 'DeepSeek получит только текст файлов и фото.' :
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

  window.addEventListener('astra-profile', async ({ detail }) => {
    profile = detail;
    cloud.disabled = true;
    if (bridge()?.screen_cloud_status) {
      try {
        const state = await bridge().screen_cloud_status();
        if (profile !== detail) return;
        offline = state.offline;
        cloud.checked = state.enabled;
        cloud.disabled = offline || profile.provider === 'none';
      } catch { cloud.checked = false; }
    }
    if (!busy && pending.length) refresh();
  });
  cloud.onchange = async () => {
    cloud.disabled = true;
    try {
      const enabled = await bridge()?.set_screen_cloud(cloud.checked);
      if (cloud.checked && !enabled) toast('Выберите облачную модель в настройках ИИ.');
      cloud.checked = Boolean(enabled);
    } catch {
      cloud.checked = false;
      toast('Не удалось изменить настройку.');
    } finally { cloud.disabled = offline || profile?.provider === 'none'; }
  };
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
    show(question, files, row) {
      previews.set(question, [...files]);
      if (previews.size > 12) previews.delete(previews.keys().next().value);
      render(question, row?.querySelector('.chat-bubble'));
    },
    reset() {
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
