import { icon } from './home_ui.mjs';
import { PRESETS, pluralRu } from './flow_graph.mjs';
import { FLOW_STORAGE_KEY, copyFlow, deleteFlow, getFlowLibrary, getSavedFlowSummaries, renameFlow } from './flow_store.mjs';

const get = id => document.getElementById(id);
const fold = text => text.toLocaleLowerCase('ru-RU').replaceAll('ё', 'е').trim();
const dateFormat = new Intl.DateTimeFormat('ru-RU', {
  day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
});
const countNodes = n => pluralRu(n, 'узел', 'узла', 'узлов');
const diagrams = {
  scenario_morning: ['sun', 'chip', 'wave'],
  flow_work_mode: ['mic', 'desktop', 'chat'],
  flow_guard: ['refresh', 'chip', 'wave'],
};

function templateCard(preset) {
  const card = document.createElement('a');
  card.className = 'scenario-card';
  card.href = 'flow_editor.html?flow=' + encodeURIComponent(preset.id);
  card.dataset.preset = preset.id;
  const top = document.createElement('div');
  top.className = 'scenario-top';
  const diagram = document.createElement('span');
  diagram.className = 'scenario-diagram';
  diagram.setAttribute('aria-hidden', 'true');
  for (const name of diagrams[preset.id] || ['flow']) {
    const tile = document.createElement('span');
    tile.append(icon(name));
    diagram.append(tile);
  }
  const size = document.createElement('small');
  size.textContent = countNodes(preset.nodeCount);
  top.append(diagram, size);
  const title = document.createElement('h3');
  title.className = 'scenario-title';
  title.append(preset.name, icon('arrow'));
  const note = document.createElement('p');
  note.className = 'scenario-desc';
  note.textContent = preset.description;
  card.append(top, title, note);
  return card;
}

export function initWorkshop(guardNavigation) {
  const list = get('workshop-list');
  const search = get('workshop-search');
  const sort = get('workshop-sort');
  const resume = get('btn-open-canvas-editor');
  const reset = get('workshop-reset');
  const dialog = get('workshop-dialog');
  const field = get('workshop-name');
  const formError = get('workshop-dialog-error');
  const feedback = get('workshop-feedback');
  let summaries = [];
  let problem = '';
  let editing = null;
  get('workshop-templates').replaceChildren(...PRESETS.map(templateCard));

  function note(text = '', error = false) {
    feedback.hidden = !text;
    feedback.textContent = text;
    feedback.dataset.tone = error ? 'error' : 'ok';
  }

  function toolsFor(item) {
    const tools = document.createElement('div');
    tools.className = 'flow-row-tools';
    for (const [action, glyph, label] of [
      ['rename', 'edit', 'Переименовать'], ['copy', 'copy', 'Создать копию'], ['delete', 'trash', 'Удалить'],
    ]) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'home-icon-button';
      button.dataset.action = action;
      button.title = label;
      button.setAttribute('aria-label', label + ' «' + item.name + '»');
      button.append(icon(glyph));
      button.addEventListener('click', () => change(item, action));
      tools.append(button);
    }
    return tools;
  }

  function row(item) {
    const li = document.createElement('li');
    li.dataset.flowId = item.id;
    const link = document.createElement('a');
    link.href = 'flow_editor.html?flow=' + encodeURIComponent(item.id);
    const name = document.createElement('strong');
    name.textContent = item.name || 'Без названия';
    name.title = name.textContent;
    const stats = document.createElement('span');
    stats.textContent = countNodes(item.nodeCount) + ' · ' + pluralRu(item.edgeCount, 'связь', 'связи', 'связей');
    const updated = document.createElement('time');
    if (Number.isFinite(item.updatedAt) && item.updatedAt > 0 && item.updatedAt < 8.64e15) {
      updated.dateTime = new Date(item.updatedAt).toISOString();
      updated.textContent = dateFormat.format(item.updatedAt);
    }
    link.append(icon('flow'), name, stats, updated);
    li.append(link, toolsFor(item));
    return li;
  }

  function render() {
    const query = fold(search.value);
    const found = summaries.filter(item => fold(item.name).includes(query));
    if (sort.value === 'name') found.sort((a, b) => a.name.localeCompare(b.name, 'ru', { numeric: true }));
    if (sort.value === 'size') found.sort((a, b) => b.nodeCount - a.nodeCount);
    get('workshop-count').textContent = problem ? '' : (query ? found.length + ' / ' : '') + summaries.length;
    search.disabled = !summaries.length;
    sort.disabled = summaries.length < 2;
    list.replaceChildren(...found.map(row));
    const empty = get('workshop-empty');
    empty.hidden = found.length > 0;
    if (found.length) return;
    const filtered = !problem && summaries.length > 0;
    empty.dataset.error = String(Boolean(problem));
    get('workshop-empty-title').textContent = problem ? 'Не удалось загрузить сценарии' :
      filtered ? 'Совпадений нет' : 'Здесь будут ваши сценарии';
    get('workshop-empty-note').textContent = problem || (filtered ?
      'Попробуйте часть названия.' : 'Выберите шаблон или создайте сценарий с нуля. Изменения сохраняются автоматически.');
    reset.hidden = !filtered && !problem;
    reset.textContent = problem ? 'Попробовать снова' : 'Сбросить поиск';
  }

  function open() {
    note();
    try {
      const library = getFlowLibrary();
      summaries = getSavedFlowSummaries(library);
      const active = summaries.find(item => item.id === library.activeId);
      resume.hidden = !active;
      resume.title = active ? 'Открыть «' + active.name + '»' : '';
      problem = '';
    } catch (error) {
      problem = error.message;
      summaries = [];
      resume.hidden = true;
    }
    if (!summaries.length) search.value = '';
    render();
  }

  function focusRow(id) {
    const item = [...list.children].find(li => li.dataset.flowId === id);
    (item?.querySelector('a') || list.querySelector('a') || get('new-flow')).focus();
  }

  function change(item, action) {
    note();
    if (action === 'copy') {
      try {
        const source = getFlowLibrary().flows.find(flow => flow.id === item.id);
        if (!source) throw new Error('Сценарий уже удалён.');
        const created = copyFlow(source);
        search.value = '';
        open();
        note('Сохранена копия «' + created.name + '».');
        focusRow(created.id);
      } catch (error) {
        note(error.message, true);
      }
      return;
    }
    editing = { item, action };
    const deleting = action === 'delete';
    field.hidden = deleting;
    field.value = item.name;
    formError.hidden = true;
    get('workshop-dialog-title').textContent = deleting ? 'Удалить сценарий?' : 'Переименовать сценарий';
    get('workshop-dialog-note').textContent = deleting ? '«' + item.name + '» будет удалён с этого устройства.' : 'Введите новое название.';
    get('workshop-confirm').textContent = deleting ? 'Удалить' : 'Сохранить';
    dialog.dataset.action = action;
    dialog.showModal();
    if (deleting) get('workshop-cancel').focus();
    else field.select();
  }

  get('workshop-cancel').addEventListener('click', () => dialog.close());
  get('workshop-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!editing) return;
    const { item, action } = editing;
    try {
      if (action === 'delete') deleteFlow(item.id, item.updatedAt);
      else renameFlow(item.id, field.value, item.updatedAt);
    } catch (error) {
      formError.hidden = false;
      formError.textContent = error.message;
      if (!field.hidden) field.focus();
      return;
    }
    editing = null;
    dialog.close();
    if (action === 'rename') search.value = '';
    open();
    note(action === 'delete' ? 'Сценарий удалён.' : 'Название сохранено.');
    focusRow(item.id);
  });

  reset.addEventListener('click', () => {
    search.value = '';
    open();
    if (!search.disabled) search.focus();
  });
  search.addEventListener('input', () => { note(); render(); });
  sort.addEventListener('change', render);
  get('tab-workshop').addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    guardNavigation(() => location.assign(link.href));
  });
  window.addEventListener('storage', event => {
    if ((event.key === FLOW_STORAGE_KEY || event.key === null) && get('tab-workshop').classList.contains('active')) open();
  });
  return { open };
}
