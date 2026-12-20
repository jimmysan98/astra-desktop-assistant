import {
  LIBRARY,
  MAX_NODES,
  NODE_HEIGHT,
  NODE_WIDTH,
  PRESETS,
  TYPES,
  arrange,
  connect,
  definition,
  freePosition,
  issues,
  makeNode,
  newFlow,
  openPreset,
  pluralRu,
  simulate,
  structure,
  summary,
} from './flow_graph.mjs';
import {
  FLOW_STORAGE_KEY,
  copyFlow,
  deleteFlow,
  focusFlow,
  getFlowLibrary,
  getSavedFlowSummaries,
  storeFlow,
} from './flow_store.mjs';
import { onPywebviewReady } from '../shared/ws_client.mjs';

const SVG_NS = 'http://www.w3.org/2000/svg';
const THEMES = new Set(['obsidian', 'titan', 'ember', 'steel', 'aurora', 'pearl']);
const MIN_ZOOM = 0.35;
const MAX_ZOOM = 2.0;
const MAX_HISTORY = 60;
const CLOCK = new Intl.DateTimeFormat('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' });

const ICONS = {
  back: 'M15 6l-6 6 6 6',
  import: 'M12 3v12m0 0-4-4m4 4 4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2',
  export: 'M12 15V3m0 0-4 4m4-4 4 4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2',
  flask: 'M9 3h6m-5 0v5.2L5.6 17a2.5 2.5 0 0 0 2.2 3.7h8.4a2.5 2.5 0 0 0 2.2-3.7L14 8.2V3M7.5 14.5h9',
  play: 'M7 4l13 8-13 8z',
  search: 'M10 4a6 6 0 1 0 0 12 6 6 0 0 0 0-12Zm5 11 5 5',
  plus: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
  panel: 'M3 4h18v16H3zM9 4v16',
  layout: 'M4 4h6v5H4zm10 0h6v5h-6zM9 15h6v5H9zM7 9v3h10V9M12 12v3',
  undo: 'M9 7 4 12l5 5M4 12h11a5 5 0 0 1 0 10h-2',
  redo: 'm15 7 5 5-5 5M20 12H9a5 5 0 0 0 0 10h2',
  more: 'M12 6h.01M12 12h.01M12 18h.01',
  save: 'M5 3h11l3 3v15H5zM8 3v6h8V3M8 21v-6h8v6',
  copy: 'M9 9h11v12H9zM5 16H3V3h12v2',
  clear: 'M4 7h16M7 7l1 13h8l1-13M9 7V4h6v3',
  trash: 'M3 6h18M9 6V3h6v3M7 6l1 14h8l1-14M10 10v6m4-6v6',
  ratio: 'M4 7V5h2m12 0h2v2M4 17v2h2m12 0h2v-2M9 9h6v6H9z',
  fit: 'M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5',
  close: 'M6 6l12 12M6 18 18 6',
  log: 'M4 6h16M4 12h12M4 18h8',
  chevron: 'm6 9 6 6 6-6',
  keys: 'M3 7h18v10H3zM7 11h2m3 0h2m3 0h1M8 14h8',
  clock: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm0 4v5l3 2',
  activity: 'M3 12h4l2.5-6 4 12 2.5-6H21',
  mic: 'M9 6a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v3m-3 0h6',
  condition: 'M12 3 21 12 12 21 3 12z',
  wave: 'M2 11v2m4-6v10m4-14v18m4-15v12m4-9v6m4-4v2',
  globe: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm0 0c-5 4-5 14 0 18 5-4 5-14 0-18ZM3 12h18',
  bell: 'M6 15V10a6 6 0 1 1 12 0v5l2 2H4zm4 4a2 2 0 0 0 4 0',
  app: 'M4 4h16v16H4zM4 9h16',
  sun: 'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M12 7a5 5 0 1 1 0 10 5 5 0 1 1 0-10Z',
};

const get = (id) => document.getElementById(id);
const fold = (value) => String(value || '').toLocaleLowerCase('ru-RU').replaceAll('ё', 'е').trim();
const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

function makeIcon(name) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add('flow-icon');
  const path = document.createElementNS(SVG_NS, 'path');
  path.setAttribute('d', ICONS[name] || ICONS.app);
  svg.append(path);
  return svg;
}

function hydrateIcons(root = document) {
  for (const host of root.querySelectorAll('[data-flow-icon]')) {
    host.replaceChildren(makeIcon(host.dataset.flowIcon));
  }
}

function syncTheme(candidate) {
  let theme = candidate;
  if (!THEMES.has(theme)) {
    try {
      theme = localStorage.getItem('astra_saved_theme') || 'obsidian';
    } catch {
      theme = 'obsidian';
    }
  }
  document.documentElement.dataset.theme = THEMES.has(theme) ? theme : 'obsidian';
}


function bezierPath(x1, y1, x2, y2) {
  const dy = y2 - y1;
  const bend = Math.max(42, Math.abs(dy) * 0.48);
  return `M ${x1} ${y1} C ${x1} ${y1 + bend}, ${x2} ${y2 - bend}, ${x2} ${y2}`;
}

function portCoords(node, kind, handle = 'default') {
  if (kind === 'input') return { x: node.position.x + NODE_WIDTH * 0.5, y: node.position.y };
  const ratio = handle === 'true' ? 0.27 : handle === 'false' ? 0.73 : 0.5;
  return { x: node.position.x + NODE_WIDTH * ratio, y: node.position.y + NODE_HEIGHT };
}

function effectLabel(node) {
  const p = node.params;
  switch (node.action) {
    case 'speak': return `Озвучить фразу: «${String(p.text || '').slice(0, 80)}»`;
    case 'open_url': return `Открыть сайт в браузере: ${p.url}`;
    case 'launch_app': return `Запустить программу: ${p.path}`;
    case 'notification': return 'В редакторе появится уведомление «' + p.title + '» — ' + p.message;
    case 'check_hardware': return 'Опросить загрузку CPU, RAM и GPU';
    case 'delay': return `Подождать ${p.milliseconds} мс`;
    default: return `${node.title}: ${summary(node)}`;
  }
}

function installClosedByFallback() {
  if ('closedBy' in HTMLDialogElement.prototype) return;
  const outside = (event, dialog) => {
    const r = dialog.getBoundingClientRect();
    return event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom;
  };
  for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
    let pressedOutside = false;
    dialog.addEventListener('pointerdown', (event) => {
      pressedOutside = outside(event, dialog);
    });
    dialog.addEventListener('pointerup', (event) => {
      if (pressedOutside && outside(event, dialog)) dialog.close();
      pressedOutside = false;
    });
  }
}

function initFlowEditor() {
  syncTheme();
  hydrateIcons();
  installClosedByFallback();

  let api = null;
  let running = false;
  let saveTimer = null;

  const state = {
    flow: newFlow(),
    persisted: false,
    dirty: false,
    selectedNodeId: null,
    selectedEdgeKey: null,
    visitedNodes: new Set(),
    failedNodes: new Set(),
    visitedEdges: new Set(),
    undo: [],
    redo: [],
    canvas: { panX: 160, panY: 72, zoom: 1, autoFit: true },
    panning: null,
    draggingNode: null,
    connecting: null,
  };

  const els = {
    nameInput: get('flow-name-input'),
    saveState: get('flow-save-state'),
    btnOpenImport: get('btn-open-import'),
    btnOpenExport: get('btn-open-export'),
    btnSimulate: get('btn-run-flow'),
    btnExecute: get('btn-execute-flow'),
    library: get('flow-library'),
    btnShowNodes: get('btn-show-nodes'),
    btnShowScenarios: get('btn-show-scenarios'),
    nodesPanel: get('flow-nodes-panel'),
    scenariosPanel: get('flow-scenarios-panel'),
    nodeSearch: get('flow-node-search'),
    nodeLibrary: get('flow-node-library'),
    btnNewFlow: get('btn-new-flow'),
    savedList: get('flow-saved-list'),
    presetList: get('flow-preset-list'),
    btnToggleLibrary: get('btn-toggle-library'),
    btnAutoLayout: get('btn-auto-layout'),
    btnUndo: get('btn-flow-undo'),
    btnRedo: get('btn-flow-redo'),
    moreMenu: get('flow-more'),
    btnSaveFlow: get('btn-save-flow'),
    btnDuplicateFlow: get('btn-duplicate-flow'),
    btnClearCanvas: get('btn-clear-canvas'),
    btnDeleteFlow: get('btn-delete-flow'),
    btnZoomOut: get('btn-zoom-out'),
    zoomText: get('zoom-level-text'),
    btnZoomIn: get('btn-zoom-in'),
    btnZoomReset: get('btn-zoom-reset'),
    btnFit: get('btn-center-view'),
    viewport: get('canvas-viewport'),
    plane: get('canvas-plane'),
    edgesGroup: get('edges-group'),
    tempWire: get('temp-wire-path'),
    nodesLayer: get('nodes-layer'),
    canvasEmpty: get('flow-canvas-empty'),
    canvasHints: get('flow-canvas-hints'),
    statusPill: get('flow-status-pill'),
    statusText: get('flow-status-text'),
    inspector: get('flow-inspector'),
    inspectorTitle: get('flow-inspector-title'),
    inspectorBody: get('flow-inspector-body'),
    btnCloseInspector: get('btn-close-inspector'),
    consoleToggle: get('console-toggle-header'),
    consoleStatus: get('console-status-pill'),
    simBranch: get('flow-simulation-branch'),
    btnClearConsole: get('btn-clear-console'),
    consoleLogs: get('console-logs-container'),
    importModal: get('import-modal'),
    btnCloseImport: get('btn-close-import'),
    btnCancelImport: get('btn-cancel-import'),
    btnConfirmImport: get('btn-confirm-import'),
    importTextarea: get('import-json-textarea'),
    importFile: get('import-file-input'),
    importError: get('flow-import-error'),
    exportModal: get('export-modal'),
    btnCloseExport: get('btn-close-export'),
    exportTextarea: get('export-json-textarea'),
    btnCopyExport: get('btn-copy-export'),
    btnDownloadExport: get('btn-download-export'),
    runModal: get('flow-run-modal'),
    runEffects: get('flow-run-effects'),
    btnConfirmRun: get('btn-confirm-run'),
    deleteModal: get('flow-delete-modal'),
    deleteDesc: get('flow-delete-description'),
    btnConfirmDelete: get('btn-confirm-delete-flow'),
    toasts: get('toast-container'),
  };

  for (const dialog of [els.importModal, els.exportModal, els.runModal, els.deleteModal]) {
    dialog.addEventListener('close', () => {
      dialog.returnValue = '';
    });
  }

  function showToast(message, tone = 'info') {
    const item = document.createElement('div');
    item.className = 'flow-toast';
    if (tone === 'error') item.dataset.tone = 'error';
    item.textContent = String(message);
    els.toasts.append(item);
    while (els.toasts.children.length > 4) els.toasts.firstElementChild.remove();
    setTimeout(() => item.remove(), 3200);
  }

  function setSaveState(text, isError = false) {
    els.saveState.textContent = text;
    if (isError) els.saveState.dataset.error = 'true';
    else delete els.saveState.dataset.error;
  }

  function setConsoleOpen(open) {
    els.consoleLogs.hidden = !open;
    els.consoleToggle.setAttribute('aria-expanded', String(open));
  }

  function setConsoleStatus(text, tone = '') {
    els.consoleStatus.textContent = text;
    if (tone) els.consoleStatus.dataset.tone = tone;
    else delete els.consoleStatus.dataset.tone;
  }

  function appendLog(message, tone = '') {
    const row = document.createElement('div');
    row.className = 'log-line';
    if (tone) row.dataset.tone = tone;
    const stamp = document.createElement('span');
    stamp.className = 'log-time';
    stamp.textContent = CLOCK.format(new Date());
    const text = document.createElement('span');
    text.textContent = String(message);
    row.append(stamp, text);
    els.consoleLogs.append(row);
    els.consoleLogs.scrollTop = els.consoleLogs.scrollHeight;
  }

  function clearSimulationHighlights() {
    state.visitedNodes.clear();
    state.visitedEdges.clear();
    state.failedNodes.clear();
    for (const node of els.nodesLayer.querySelectorAll('[data-failed="true"],[data-visited="true"]')) {
      node.dataset.failed = node.dataset.visited = 'false';
    }
    for (const edge of els.edgesGroup.querySelectorAll('[data-visited="true"]')) edge.dataset.visited = 'false';
  }

  function edgeKey(edge) {
    return `${edge.from}:${edge.handle}:${edge.to}`;
  }

  function snapshot() {
    return structuredClone({ name: state.flow.name, nodes: state.flow.nodes, edges: state.flow.edges });
  }

  function pushUndo() {
    state.undo.push(snapshot());
    if (state.undo.length > MAX_HISTORY) state.undo.shift();
    state.redo.length = 0;
    updateHistoryButtons();
  }

  function updateHistoryButtons() {
    els.btnUndo.disabled = state.undo.length === 0;
    els.btnRedo.disabled = state.redo.length === 0;
  }

  function flushSave(notify = false) {
    clearTimeout(saveTimer);
    saveTimer = null;
    try {
      const normalized = structure(state.flow, { keepId: true });
      normalized.name = state.flow.name.trim().slice(0, 90) || 'Новый сценарий';
      // Inspector callbacks still refer to the live node objects while the user types.
      storeFlow(normalized);
      state.persisted = true;
      state.dirty = false;
      setSaveState('Сохранено');
      renderSavedLists();
      if (notify) showToast('Сценарий сохранён');
      return true;
    } catch (error) {
      setSaveState('Ошибка сохранения', true);
      if (notify) showToast(error?.message || 'Не удалось сохранить сценарий', 'error');
      return false;
    }
  }

  function saveBeforeSwitch() {
    if (running) {
      showToast('Дождитесь завершения сценария.');
      return false;
    }
    if (!state.dirty || flushSave()) return true;
    showToast('Изменения не сохранены. Проверьте поля или экспортируйте сценарий.', 'error');
    return false;
  }

  function scheduleSave() {
    state.dirty = true;
    setSaveState('Сохранение…');
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      flushSave(false);
    }, 350);
  }

  function applyTransform() {
    els.plane.style.transform = `translate(${state.canvas.panX}px, ${state.canvas.panY}px) scale(${state.canvas.zoom})`;
    els.zoomText.textContent = `${Math.round(state.canvas.zoom * 100)}%`;
  }

  function clientToCanvas(clientX, clientY) {
    const rect = els.viewport.getBoundingClientRect();
    return {
      x: (clientX - rect.left - state.canvas.panX) / state.canvas.zoom,
      y: (clientY - rect.top - state.canvas.panY) / state.canvas.zoom,
    };
  }

  function fitView() {
    state.canvas.autoFit = true;
    const vw = els.viewport.clientWidth || 640;
    const vh = els.viewport.clientHeight || 420;
    if (!state.flow.nodes.length) {
      state.canvas.zoom = 1;
      state.canvas.panX = Math.round(vw / 2 - NODE_WIDTH / 2);
      state.canvas.panY = Math.round(vh / 2 - NODE_HEIGHT / 2);
      applyTransform();
      return;
    }
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const node of state.flow.nodes) {
      minX = Math.min(minX, node.position.x);
      maxX = Math.max(maxX, node.position.x + NODE_WIDTH);
      minY = Math.min(minY, node.position.y);
      maxY = Math.max(maxY, node.position.y + NODE_HEIGHT);
    }
    const pad = clamp(Math.min(vw, vh) * 0.06, 14, 36);
    const bottom = 24; // Keep ports above the status pill.
    const graphW = Math.max(NODE_WIDTH, maxX - minX);
    const graphH = Math.max(NODE_HEIGHT, maxY - minY);
    const zoom = clamp(Math.min((vw - pad * 2) / graphW, (vh - pad * 2 - bottom) / graphH), MIN_ZOOM, 1.1);
    state.canvas.zoom = zoom;
    state.canvas.panX = Math.round((vw - graphW * zoom) / 2 - minX * zoom);
    state.canvas.panY = Math.round((vh - bottom - graphH * zoom) / 2 - minY * zoom);
    applyTransform();
  }

  function zoomBy(factor, anchorX = null, anchorY = null) {
    state.canvas.autoFit = false;
    const rect = els.viewport.getBoundingClientRect();
    const px = anchorX === null ? rect.width / 2 : anchorX;
    const py = anchorY === null ? rect.height / 2 : anchorY;
    const nextZoom = clamp(state.canvas.zoom * factor, MIN_ZOOM, MAX_ZOOM);
    const ratio = nextZoom / state.canvas.zoom;
    state.canvas.panX = px - (px - state.canvas.panX) * ratio;
    state.canvas.panY = py - (py - state.canvas.panY) * ratio;
    state.canvas.zoom = nextZoom;
    applyTransform();
  }

  function cancelConnection() {
    if (!state.connecting) return;
    state.connecting = null;
    els.tempWire.hidden = true;
    els.tempWire.removeAttribute('d');
    els.canvasHints.hidden = true;
    for (const port of els.nodesLayer.querySelectorAll('.port-handle[aria-pressed="true"]')) {
      port.setAttribute('aria-pressed', 'false');
    }
  }

  function startConnection(fromId, handle, buttonEl, pointerId = null) {
    const node = state.flow.nodes.find((entry) => entry.id === fromId);
    if (!node) return;
    cancelConnection();
    const origin = portCoords(node, 'output', handle);
    state.connecting = { fromId, handle, origin, pointerId, moved: false };
    buttonEl?.setAttribute('aria-pressed', 'true');
    els.canvasHints.hidden = false;
    els.tempWire.hidden = false;
    els.tempWire.setAttribute('d', bezierPath(origin.x, origin.y, origin.x, origin.y));
  }

  function completeConnection(targetNodeId) {
    if (!state.connecting) return;
    const { fromId, handle } = state.connecting;
    cancelConnection();
    const draft = structuredClone(state.flow);
    const problem = connect(draft, fromId, targetNodeId, handle);
    if (problem) {
      showToast(problem, 'error');
      return;
    }
    pushUndo();
    connect(state.flow, fromId, targetNodeId, handle);
    clearSimulationHighlights();
    scheduleSave();
    renderAll();
  }

  function renderPalette() {
    const query = fold(els.nodeSearch.value);
    const groups = new Map(Object.keys(TYPES).map((type) => [type, []]));
    for (const [key, entry] of Object.entries(LIBRARY)) {
      const hay = fold(`${entry.title} ${TYPES[entry.type].group} ${entry.action} ${entry.category}`);
      if (!query || hay.includes(query)) groups.get(entry.type).push([key, entry]);
    }
    const fragment = document.createDocumentFragment();
    let total = 0;
    for (const [type, entries] of groups) {
      if (!entries.length) continue;
      total += entries.length;
      const section = document.createElement('section');
      section.className = 'flow-palette-group';
      const heading = document.createElement('h2');
      heading.textContent = TYPES[type].group;
      const list = document.createElement('div');
      list.className = 'flow-palette-items';
      for (const [key, entry] of entries) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'palette-item';
        button.draggable = true;
        button.dataset.nodeKey = key;
        button.dataset.type = entry.type;
        button.title = `${entry.title} — ${TYPES[entry.type].note}`;

        const tile = document.createElement('span');
        tile.className = 'flow-tile-icon';
        tile.append(makeIcon(entry.icon));

        const label = document.createElement('span');
        label.textContent = entry.title;

        button.append(tile, label);
        button.addEventListener('dragstart', (event) => {
          event.dataTransfer?.setData('application/x-astra-node', key);
          event.dataTransfer?.setData('text/plain', key);
          if (event.dataTransfer) event.dataTransfer.effectAllowed = 'copy';
        });
        button.addEventListener('click', () => addNodeAtCenter(key));
        list.append(button);
      }
      section.append(heading, list);
      fragment.append(section);
    }
    if (!total) {
      const none = document.createElement('p');
      none.className = 'flow-no-results';
      none.textContent = 'Узлы по запросу не найдены.';
      fragment.append(none);
    }
    els.nodeLibrary.replaceChildren(fragment);
  }

  function renderSavedLists() {
    let saved = [];
    let problem = '';
    try {
      saved = getSavedFlowSummaries();
    } catch (error) {
      problem = error.message;
    }
    const savedItems = saved.map((entry) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'flow-scenario-button';
      button.dataset.flowId = entry.id;
      if (state.persisted && entry.id === state.flow.id) button.setAttribute('aria-current', 'true');
      const tile = document.createElement('span');
      tile.className = 'flow-tile-icon';
      tile.append(makeIcon('layout'));
      const title = document.createElement('span');
      title.textContent = entry.name || 'Без названия';
      title.title = title.textContent;
      const count = document.createElement('small');
      count.textContent = pluralRu(entry.nodeCount, 'узел', 'узла', 'узлов');
      button.append(tile, title, count);
      button.addEventListener('click', () => {
        if (saveBeforeSwitch()) loadSavedById(entry.id);
      });
      return button;
    });
    if (!savedItems.length) {
      const empty = document.createElement('p');
      empty.className = 'flow-no-results';
      empty.textContent = problem || 'Сохранённых сценариев пока нет.';
      els.savedList.replaceChildren(empty);
    } else {
      els.savedList.replaceChildren(...savedItems);
    }

    const presetButtons = PRESETS.map((preset) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'flow-scenario-button';
      button.dataset.presetId = preset.id;
      const tile = document.createElement('span');
      tile.className = 'flow-tile-icon';
      tile.append(makeIcon(preset.icon || 'layout'));
      const title = document.createElement('span');
      title.textContent = preset.name;
      const tag = document.createElement('small');
      tag.textContent = 'шаблон';
      button.append(tile, title, tag);
      button.addEventListener('click', () => {
        const opened = openPreset(preset.id);
        if (!opened || !saveBeforeSwitch()) return;
        loadFlow(opened, { persisted: false, label: 'Шаблон' });
        showToast(`Открыт шаблон «${opened.name}»`);
      });
      return button;
    });
    els.presetList.replaceChildren(...presetButtons);
  }

  function addNode(key, position) {
    if (!Object.hasOwn(LIBRARY, key)) return null;
    if (state.flow.nodes.length >= MAX_NODES) {
      showToast('Достигнут предел узлов в сценарии.', 'error');
      return null;
    }
    pushUndo();
    const node = makeNode(key, { x: Math.round(position.x), y: Math.round(position.y) });
    state.flow.nodes.push(node);
    state.selectedNodeId = node.id;
    state.selectedEdgeKey = null;
    clearSimulationHighlights();
    scheduleSave();
    renderAll();
    return node;
  }

  function addNodeAtCenter(key) {
    const rect = els.viewport.getBoundingClientRect();
    const canvas = state.canvas;
    const position = freePosition(state.flow.nodes, {
      x: (rect.width / 2 - canvas.panX) / canvas.zoom - NODE_WIDTH / 2,
      y: (rect.height / 2 - canvas.panY) / canvas.zoom - NODE_HEIGHT / 2,
    });
    if (!position) {
      showToast('Нет свободного места. Примените автораскладку.', 'error');
      return;
    }
    const node = addNode(key, position);
    if (!node) return;
    if (narrowLayout.matches) setLibraryVisible(false);
    if (canvas.autoFit) fitView();
    const left = position.x * canvas.zoom + canvas.panX;
    const top = position.y * canvas.zoom + canvas.panY;
    const w = els.viewport.clientWidth, h = els.viewport.clientHeight;
    if (left < 0 || top < 0 || left + NODE_WIDTH * canvas.zoom > w || top + NODE_HEIGHT * canvas.zoom > h) {
      canvas.panX = w / 2 - (position.x + NODE_WIDTH / 2) * canvas.zoom;
      canvas.panY = h / 2 - (position.y + NODE_HEIGHT / 2) * canvas.zoom;
      canvas.autoFit = false;
      applyTransform();
    }
    return node;
  }

  function removeNode(nodeId) {
    if (!state.flow.nodes.some((n) => n.id === nodeId)) return;
    pushUndo();
    state.flow.nodes = state.flow.nodes.filter((n) => n.id !== nodeId);
    state.flow.edges = state.flow.edges.filter((e) => e.from !== nodeId && e.to !== nodeId);
    if (state.selectedNodeId === nodeId) state.selectedNodeId = null;
    if (state.connecting?.fromId === nodeId) cancelConnection();
    clearSimulationHighlights();
    scheduleSave();
    renderAll();
  }

  function removeEdge(key) {
    const before = state.flow.edges.length;
    const remaining = state.flow.edges.filter((edge) => edgeKey(edge) !== key);
    if (remaining.length === before) return;
    pushUndo();
    state.flow.edges = remaining;
    if (state.selectedEdgeKey === key) state.selectedEdgeKey = null;
    clearSimulationHighlights();
    scheduleSave();
    renderAll();
  }

  function renderEdges() {
    const byId = new Map(state.flow.nodes.map((node) => [node.id, node]));
    const fragment = document.createDocumentFragment();
    for (const edge of state.flow.edges) {
      const fromNode = byId.get(edge.from);
      const toNode = byId.get(edge.to);
      if (!fromNode || !toNode) continue;
      const start = portCoords(fromNode, 'output', edge.handle);
      const end = portCoords(toNode, 'input');
      const d = bezierPath(start.x, start.y, end.x, end.y);
      const key = edgeKey(edge);

      const group = document.createElementNS(SVG_NS, 'g');
      group.setAttribute('class', 'flow-edge');
      group.dataset.handle = edge.handle;
      group.dataset.edgeKey = key;
      group.dataset.selected = String(state.selectedEdgeKey === key);
      group.dataset.visited = String(state.visitedEdges.has(key));
      group.setAttribute('tabindex', '0');
      group.setAttribute('role', 'button');
      const branchText = edge.handle === 'true' ? ' (Да)' : edge.handle === 'false' ? ' (Нет)' : '';
      group.setAttribute('aria-label', `Связь: ${fromNode.title}${branchText} → ${toNode.title}. Delete удаляет.`);

      const hit = document.createElementNS(SVG_NS, 'path');
      hit.setAttribute('class', 'flow-edge-hit');
      hit.setAttribute('d', d);

      const visible = document.createElementNS(SVG_NS, 'path');
      visible.setAttribute('class', 'flow-edge-path');
      visible.setAttribute('d', d);

      group.append(hit, visible);
      group.addEventListener('pointerdown', (event) => event.stopPropagation());
      group.addEventListener('click', (event) => {
        event.stopPropagation();
        state.selectedEdgeKey = key;
        state.selectedNodeId = null;
        renderAll();
      });
      group.addEventListener('keydown', (event) => {
        if (event.key === 'Delete' || event.key === 'Backspace') {
          event.preventDefault();
          removeEdge(key);
        }
      });
      fragment.append(group);
    }
    els.edgesGroup.replaceChildren(fragment);
  }

  function renderNodes(issueIds) {
    const fragment = document.createDocumentFragment();
    for (const node of state.flow.nodes) {
      const tmpl = definition(node);
      const card = document.createElement('div');
      card.className = 'flow-node';
      card.dataset.nodeId = node.id;
      card.dataset.type = node.type;
      card.dataset.selected = String(state.selectedNodeId === node.id);
      card.dataset.failed = String(state.failedNodes.has(node.id));
      card.dataset.visited = String(state.visitedNodes.has(node.id) && !state.failedNodes.has(node.id));
      card.dataset.issue = String(issueIds.has(node.id));
      card.style.left = `${node.position.x}px`;
      card.style.top = `${node.position.y}px`;

      if (node.type !== 'trigger') {
        const inputPort = document.createElement('button');
        inputPort.type = 'button';
        inputPort.className = 'port-handle port-input';
        inputPort.dataset.port = 'input';
        inputPort.dataset.nodeId = node.id;
        inputPort.title = 'Вход узла';
        inputPort.setAttribute('aria-label', `Вход узла «${node.title}»`);
        inputPort.addEventListener('pointerdown', (event) => event.stopPropagation());
        inputPort.addEventListener('click', (event) => {
          event.stopPropagation();
          if (state.connecting) completeConnection(node.id);
        });
        card.append(inputPort);
      }

      const header = document.createElement('div');
      header.className = 'node-header';

      const selectBtn = document.createElement('button');
      selectBtn.type = 'button';
      selectBtn.className = 'node-select';

      const badge = document.createElement('span');
      badge.className = 'node-type-badge';
      badge.append(makeIcon(tmpl?.icon || 'app'));
      const badgeText = document.createElement('span');
      badgeText.textContent = TYPES[node.type]?.name || node.type;
      badge.append(badgeText);

      const title = document.createElement('span');
      title.className = 'node-title';
      title.textContent = node.title;

      selectBtn.append(badge, title);
      // Ports and the delete button handle their own gestures and stop propagation.
      let dragged = false;
      card.addEventListener('pointerdown', (event) => {
        if (event.button !== 0 || !event.isPrimary) return;
        event.stopPropagation();
        dragged = false;
        if (state.connecting) {
          if (node.type !== 'trigger') completeConnection(node.id);
          else cancelConnection();
          return;
        }
        const point = clientToCanvas(event.clientX, event.clientY);
        card.setPointerCapture(event.pointerId);
        state.draggingNode = {
          nodeId: node.id,
          cardEl: card,
          pointerId: event.pointerId,
          startClientX: event.clientX,
          startClientY: event.clientY,
          offsetX: point.x - node.position.x,
          offsetY: point.y - node.position.y,
          autoFit: state.canvas.autoFit,
          moved: false,
        };
      });
      card.addEventListener('pointerup', () => {
        // Pointer capture also produces a click after a drag. Keep keyboard activation.
        dragged = state.draggingNode?.moved;
      });
      card.addEventListener('click', (event) => {
        event.stopPropagation();
        if (state.connecting || (dragged && event.detail > 0)) return;
        state.selectedNodeId = node.id;
        state.selectedEdgeKey = null;
        renderAll();
      });

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'node-delete-btn';
      delBtn.title = 'Удалить узел';
      delBtn.setAttribute('aria-label', `Удалить узел «${node.title}»`);
      delBtn.append(makeIcon('close'));
      delBtn.addEventListener('pointerdown', (event) => event.stopPropagation());
      delBtn.addEventListener('click', (event) => {
        event.stopPropagation();
        removeNode(node.id);
      });

      header.append(selectBtn, delBtn);

      const desc = document.createElement('p');
      desc.className = 'node-summary';
      desc.textContent = summary(node);

      card.append(header, desc);

      const attachOutputPort = (cls, handle, labelText, ariaLabel) => {
        const port = document.createElement('button');
        port.type = 'button';
        port.className = `port-handle ${cls}`;
        port.dataset.port = 'output';
        port.dataset.handle = handle;
        port.dataset.nodeId = node.id;
        port.setAttribute('aria-label', ariaLabel);
        port.setAttribute('aria-pressed', String(
          state.connecting?.fromId === node.id && state.connecting?.handle === handle
        ));
        port.title = ariaLabel;
        port.addEventListener('pointerdown', (event) => {
          if (event.button !== 0) return;
          event.stopPropagation();
          startConnection(node.id, handle, port, event.pointerId);
        });
        port.addEventListener('click', (event) => {
          event.stopPropagation();
          if (!state.connecting) startConnection(node.id, handle, port);
        });
        card.append(port);
        if (labelText) {
          const tag = document.createElement('span');
          tag.className = handle === 'true' ? 'port-label-true' : 'port-label-false';
          tag.setAttribute('aria-hidden', 'true');
          tag.textContent = labelText;
          card.append(tag);
        }
      };

      if (node.type === 'condition') {
        attachOutputPort('port-output-true', 'true', 'Да', `Выход «Да» узла «${node.title}»`);
        attachOutputPort('port-output-false', 'false', 'Нет', `Выход «Нет» узла «${node.title}»`);
      } else {
        attachOutputPort('port-output', 'default', '', `Выход узла «${node.title}»`);
      }

      fragment.append(card);
    }
    els.nodesLayer.replaceChildren(fragment);
  }

  function renderInspector(flowIssues) {
    const node = state.flow.nodes.find((entry) => entry.id === state.selectedNodeId);
    if (!node) {
      els.inspector.hidden = true;
      els.inspectorBody.replaceChildren();
      return;
    }
    const tmpl = definition(node);
    els.inspector.hidden = false;
    els.inspectorTitle.textContent = tmpl?.title || 'Параметры';

    const fragment = document.createDocumentFragment();

    const makeField = (labelText, controlEl) => {
      const wrapper = document.createElement('label');
      wrapper.className = 'inspector-field';
      const caption = document.createElement('span');
      caption.textContent = labelText;
      wrapper.append(caption, controlEl);
      return wrapper;
    };

    const titleInput = document.createElement('input');
    titleInput.type = 'text';
    titleInput.className = 'flow-input';
    titleInput.maxLength = 90;
    titleInput.value = node.title;
    titleInput.dataset.inspectorField = 'title';
    let titleUndoCaptured = false;
    titleInput.addEventListener('focus', () => { titleUndoCaptured = false; });
    titleInput.addEventListener('input', () => {
      if (!titleUndoCaptured) {
        pushUndo();
        titleUndoCaptured = true;
      }
      node.title = titleInput.value.trim().slice(0, 90) || tmpl?.title || node.action;
      updateLiveNodeCard(node);
      scheduleSave();
    });
    fragment.append(makeField('Название узла', titleInput));

    const issueBox = document.createElement('p');
    issueBox.className = 'flow-error';
    const syncIssueBox = () => {
      const currentIssues = issues(state.flow);
      const found = currentIssues.find((entry) => entry.id === node.id);
      issueBox.hidden = !found;
      issueBox.textContent = found ? found.message : '';
      updateStatus(currentIssues);
    };

    for (const field of tmpl?.fields || []) {
      let control;
      if (field.control === 'select') {
        control = document.createElement('select');
        control.className = 'flow-input';
        for (const [val, label] of Object.entries(field.options)) {
          const opt = document.createElement('option');
          opt.value = val;
          opt.textContent = label;
          control.append(opt);
        }
        control.value = String(node.params[field.key] ?? field.value);
      } else if (field.control === 'textarea') {
        control = document.createElement('textarea');
        control.className = 'flow-input';
        control.rows = 3;
        if (field.maxLength) control.maxLength = field.maxLength;
        control.value = String(node.params[field.key] ?? '');
      } else {
        control = document.createElement('input');
        control.className = 'flow-input';
        control.type = field.control === 'number' ? 'number'
          : field.control === 'time' ? 'time'
          : field.control === 'url' ? 'url' : 'text';
        if (field.min !== undefined) control.min = String(field.min);
        if (field.max !== undefined) control.max = String(field.max);
        if (field.maxLength) control.maxLength = field.maxLength;
        control.value = String(node.params[field.key] ?? '');
      }
      control.dataset.paramKey = field.key;
      let fieldUndoCaptured = false;
      control.addEventListener('focus', () => { fieldUndoCaptured = false; });
      const onChange = () => {
        if (!fieldUndoCaptured) {
          pushUndo();
          fieldUndoCaptured = true;
        }
        if (field.control === 'number') {
          node.params[field.key] = control.value === '' ? Number.NaN : Number(control.value);
        } else {
          node.params[field.key] = control.value;
        }
        clearSimulationHighlights();
        updateLiveNodeCard(node);
        syncIssueBox();
        scheduleSave();
      };
      control.addEventListener(field.control === 'select' ? 'change' : 'input', onChange);
      fragment.append(makeField(field.label, control));
    }

    if (node.action === 'variable_equals') {
      const opSelect = document.createElement('select');
      opSelect.className = 'flow-input';
      for (const [val, label] of [['==', 'Равно'], ['!=', 'Не равно']]) {
        const opt = document.createElement('option');
        opt.value = val;
        opt.textContent = label;
        opSelect.append(opt);
      }
      opSelect.value = node.params.operator || '==';
      opSelect.dataset.paramKey = 'operator';
      opSelect.addEventListener('change', () => {
        pushUndo();
        node.params.operator = opSelect.value;
        updateLiveNodeCard(node);
        scheduleSave();
      });
      fragment.append(makeField('Сравнение', opSelect));

      const actualInput = document.createElement('input');
      actualInput.type = 'text';
      actualInput.className = 'flow-input';
      actualInput.placeholder = 'Для локальной симуляции';
      actualInput.value = Object.hasOwn(node.params, 'actual') ? String(node.params.actual) : '';
      actualInput.dataset.paramKey = 'actual';
      actualInput.addEventListener('input', () => {
        if (actualInput.value === '') delete node.params.actual;
        else node.params.actual = actualInput.value;
        scheduleSave();
      });
      fragment.append(makeField('Тестовое значение (симуляция)', actualInput));
    }

    if (node.type === 'action') {
      const policy = document.createElement('select');
      policy.className = 'flow-input';
      for (const [val, label] of [['stop', 'Остановить сценарий'], ['continue', 'Продолжить дальше']]) {
        const opt = document.createElement('option');
        opt.value = val;
        opt.textContent = label;
        policy.append(opt);
      }
      policy.value = node.error_policy || 'stop';
      policy.dataset.inspectorField = 'error_policy';
      policy.addEventListener('change', () => {
        pushUndo();
        node.error_policy = policy.value;
        scheduleSave();
      });
      fragment.append(makeField('При ошибке шага', policy));
    }

    const currentIssue = flowIssues.find((entry) => entry.id === node.id);
    issueBox.hidden = !currentIssue;
    issueBox.textContent = currentIssue ? currentIssue.message : '';
    fragment.append(issueBox);

    const related = state.flow.edges.filter((edge) => edge.from === node.id || edge.to === node.id);
    if (related.length) {
      const linksBlock = document.createElement('div');
      linksBlock.className = 'inspector-links';
      const title = document.createElement('h3');
      title.textContent = 'Связи узла';
      linksBlock.append(title);
      const byId = new Map(state.flow.nodes.map((entry) => [entry.id, entry]));
      for (const edge of related) {
        const row = document.createElement('div');
        row.className = 'inspector-link';
        const label = document.createElement('span');
        const other = byId.get(edge.from === node.id ? edge.to : edge.from);
        const branch = edge.handle === 'true' ? 'Да → ' : edge.handle === 'false' ? 'Нет → ' : '→ ';
        label.textContent = edge.from === node.id
          ? `${branch}${other?.title || edge.to}`
          : `← ${other?.title || edge.from}`;
        label.title = label.textContent;
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'flow-button flow-icon-button';
        del.title = 'Удалить связь';
        del.setAttribute('aria-label', `Удалить связь ${label.textContent}`);
        del.append(makeIcon('trash'));
        del.addEventListener('click', () => removeEdge(edgeKey(edge)));
        row.append(label, del);
        linksBlock.append(row);
      }
      fragment.append(linksBlock);
    }

    els.inspectorBody.replaceChildren(fragment);
  }

  function updateLiveNodeCard(node) {
    const card = els.nodesLayer.querySelector(`.flow-node[data-node-id="${CSS.escape(node.id)}"]`);
    if (!card) return;
    const titleEl = card.querySelector('.node-title');
    if (titleEl) titleEl.textContent = node.title;
    const summaryEl = card.querySelector('.node-summary');
    if (summaryEl) summaryEl.textContent = summary(node);
    const currentIssues = issues(state.flow);
    card.dataset.issue = String(currentIssues.some((entry) => entry.id === node.id));
  }

  function updateStatus(flowIssues = issues(state.flow)) {
    const nodeCount = state.flow.nodes.length;
    const edgeCount = state.flow.edges.length;
    els.canvasEmpty.hidden = nodeCount > 0;
    els.statusPill.dataset.empty = String(nodeCount === 0);
    els.statusPill.dataset.issue = String(flowIssues.length > 0);
    const baseText = `${pluralRu(nodeCount, 'узел', 'узла', 'узлов')} · ${pluralRu(edgeCount, 'связь', 'связи', 'связей')}`;
    els.statusText.textContent = flowIssues.length ? `${baseText} · Проверить: ${flowIssues.length}` : baseText;
    els.btnSimulate.disabled = running || nodeCount === 0;
    els.btnExecute.disabled = running || nodeCount === 0 || flowIssues.length > 0 || !api?.execute_flow;
  }

  function renderAll() {
    const flowIssues = issues(state.flow);
    const issueIds = new Set(flowIssues.map((entry) => entry.id));
    els.nameInput.value = state.flow.name;
    renderEdges();
    renderNodes(issueIds);
    renderInspector(flowIssues);
    updateStatus(flowIssues);
    updateHistoryButtons();
    applyTransform();
  }

  function loadFlow(nextFlow, { persisted = false, label = 'Черновик' } = {}) {
    clearTimeout(saveTimer);
    saveTimer = null;
    cancelConnection();
    state.flow = nextFlow;
    state.persisted = persisted;
    state.dirty = false;
    state.selectedNodeId = null;
    state.selectedEdgeKey = null;
    state.undo.length = 0;
    state.redo.length = 0;
    clearSimulationHighlights();
    setSaveState(label);
    setConsoleStatus('Готов к проверке');
    renderSavedLists();
    renderAll();
    fitView();
  }

  function loadSavedById(id) {
    try {
      const store = getFlowLibrary();
      const raw = store.flows.find((entry) => entry?.id === id);
      if (!raw) return false;
      const clean = structure(raw, { keepId: true });
      focusFlow(clean.id);
      loadFlow(clean, { persisted: true, label: 'Сохранено' });
      return true;
    } catch (error) {
      showToast(error?.message || 'Не удалось открыть сценарий', 'error');
      return false;
    }
  }

  function runSimulation(dateOverride = null) {
    clearSimulationHighlights();
    const flowIssues = issues(state.flow);
    setConsoleOpen(true);
    if (flowIssues.length) {
      for (const issue of flowIssues) {
        appendLog(`Ошибка параметров («${issue.title}»): ${issue.message}`, 'error');
      }
      setConsoleStatus('Исправьте параметры узлов', 'error');
      state.selectedNodeId = flowIssues[0].id;
      renderAll();
      return { ok: false, issues: flowIssues };
    }
    const mode = els.simBranch.value || 'auto';
    const simDate = dateOverride instanceof Date ? dateOverride : new Date();
    const result = simulate(state.flow, mode, simDate);
    appendLog(`Симуляция (локально, без действий ОС): «${state.flow.name}»`);
    for (const [index, step] of result.steps.entries()) {
      state.visitedNodes.add(step.id);
      const branchNote = step.branch === 'true' ? ' → ветвь «Да»'
        : step.branch === 'false' ? ' → ветвь «Нет»' : '';
      appendLog(`${index + 1}. ${step.title}${branchNote}`);
    }
    for (const edge of result.links) {
      state.visitedEdges.add(edgeKey(edge));
    }
    appendLog(`Симуляция завершена: пройдено шагов — ${result.steps.length}`, 'ok');
    setConsoleStatus(`Симуляция: ${pluralRu(result.steps.length, 'шаг', 'шага', 'шагов')}`, 'ok');
    renderAll();
    return { ok: true, ...result };
  }

  function openRunConfirmation() {
    if (running || els.runModal.open) return;
    const flowIssues = issues(state.flow);
    if (flowIssues.length || !state.flow.nodes.length || !api?.execute_flow) {
      if (flowIssues.length) {
        setConsoleOpen(true);
        appendLog(`Запуск отменён: ${flowIssues[0].message}`, 'error');
        setConsoleStatus('Исправьте параметры узлов', 'error');
        state.selectedNodeId = flowIssues[0].id;
        renderAll();
      }
      return;
    }
    const actionNodes = state.flow.nodes.filter((node) => node.type === 'action');
    const items = (actionNodes.length ? actionNodes : []).map((node) => {
      const li = document.createElement('li');
      li.textContent = effectLabel(node);
      return li;
    });
    if (!items.length) {
      const li = document.createElement('li');
      li.textContent = 'Сценарий не содержит внешних действий.';
      items.push(li);
    }
    els.runEffects.replaceChildren(...items);
    get('flow-run-name').textContent = state.flow.name || 'Новый сценарий';
    els.runModal.showModal();
  }

  function setRunning(value) {
    running = value;
    for (const area of document.querySelectorAll('.flow-stage, .flow-canvas-tools, .flow-sidebar, .flow-name')) {
      area.inert = value;
    }
    els.btnOpenImport.disabled = value;
    updateStatus();
  }

  async function executeRealFlow() {
    if (running || !els.runModal.open || !api?.execute_flow) return;
    els.runModal.close('confirm');
    const flowIssues = issues(state.flow);
    if (flowIssues.length) {
      showToast(flowIssues[0].message, 'error');
      return;
    }
    let payload;
    try {
      const clean = structure(state.flow, { keepId: true });
      payload = {
        id: clean.id,
        name: clean.name,
        nodes: clean.nodes.map((node) => {
          const params = { ...node.params };
          delete params.arguments;
          return {
            id: node.id,
            type: node.type,
            category: node.category,
            action: node.action,
            title: node.title,
            params,
            position: { ...node.position },
            ...(node.error_policy ? { error_policy: node.error_policy } : {}),
          };
        }),
        edges: clean.edges.map((edge) => ({ from: edge.from, to: edge.to, handle: edge.handle })),
      };
    } catch (error) {
      showToast(error?.message || 'Сценарий не прошёл проверку перед запуском.', 'error');
      return;
    }

    setRunning(true);
    clearSimulationHighlights();
    setConsoleOpen(true);
    setConsoleStatus('Выполнение сценария…');
    appendLog(`Запуск сценария: «${payload.name}»`);
    try {
      const result = await api.execute_flow(payload);
      if (Array.isArray(result?.executed_nodes)) {
        for (const id of result.executed_nodes) state.visitedNodes.add(id);
      }
      if (Array.isArray(result?.log)) {
        for (const line of result.log) appendLog(String(line));
      }
      if (Array.isArray(result?.notifications)) {
        for (const { title, message } of result.notifications) {
          const text = [title, message].filter(Boolean).join(' — ');
          if (text) {
            appendLog(text, 'ok');
            showToast(text);
          }
        }
      }
      if (result?.success) {
        appendLog('Сценарий выполнен успешно.', 'ok');
        setConsoleStatus('Выполнено', 'ok');
        showToast('Сценарий выполнен');
      } else {
        if (Array.isArray(result?.failed_nodes)) {
          for (const id of result.failed_nodes) state.failedNodes.add(id);
        }
        const failed = state.flow.nodes.find(node => node.id === result?.failed_node);
        if (failed) {
          state.failedNodes.add(failed.id);
          state.selectedNodeId = failed.id;
          state.selectedEdgeKey = null;
        }
        const message = (failed ? '«' + failed.title + '». ' : '') + (result?.error || 'Не удалось выполнить сценарий.');
        appendLog(`Ошибка выполнения: ${message}`, 'error');
        setConsoleStatus('Ошибка выполнения', 'error');
        showToast(message, 'error');
      }
    } catch (error) {
      const message = error?.message || 'Ошибка связи с приложением.';
      appendLog(`Ошибка выполнения: ${message}`, 'error');
      setConsoleStatus('Ошибка выполнения', 'error');
      showToast(message, 'error');
    } finally {
      setRunning(false);
      renderAll();
      if (state.failedNodes.size) fitView();
    }
  }

  function undo() {
    if (!state.undo.length) return;
    state.redo.push(snapshot());
    const previous = state.undo.pop();
    Object.assign(state.flow, previous);
    if (!state.flow.nodes.some((n) => n.id === state.selectedNodeId)) state.selectedNodeId = null;
    state.selectedEdgeKey = null;
    clearSimulationHighlights();
    scheduleSave();
    renderAll();
  }

  function redo() {
    if (!state.redo.length) return;
    state.undo.push(snapshot());
    const next = state.redo.pop();
    Object.assign(state.flow, next);
    if (!state.flow.nodes.some((n) => n.id === state.selectedNodeId)) state.selectedNodeId = null;
    state.selectedEdgeKey = null;
    clearSimulationHighlights();
    scheduleSave();
    renderAll();
  }

  // --- Event wiring ---
  els.nameInput.addEventListener('input', () => {
    state.flow.name = els.nameInput.value.slice(0, 90);
    scheduleSave();
  });

  els.btnShowNodes.addEventListener('click', () => {
    els.btnShowNodes.setAttribute('aria-pressed', 'true');
    els.btnShowScenarios.setAttribute('aria-pressed', 'false');
    els.nodesPanel.hidden = false;
    els.scenariosPanel.hidden = true;
  });

  els.btnShowScenarios.addEventListener('click', () => {
    els.btnShowNodes.setAttribute('aria-pressed', 'false');
    els.btnShowScenarios.setAttribute('aria-pressed', 'true');
    els.nodesPanel.hidden = true;
    els.scenariosPanel.hidden = false;
    renderSavedLists();
  });

  els.nodeSearch.addEventListener('input', renderPalette);

  function setLibraryVisible(visible) {
    els.library.hidden = !visible;
    const label = visible ? 'Скрыть библиотеку' : 'Показать библиотеку';
    els.btnToggleLibrary.setAttribute('aria-expanded', String(visible));
    els.btnToggleLibrary.setAttribute('aria-label', label);
    els.btnToggleLibrary.title = label;
  }
  const narrowLayout = matchMedia('(max-width: 680px)');
  setLibraryVisible(!narrowLayout.matches);
  narrowLayout.addEventListener('change', () => setLibraryVisible(!narrowLayout.matches));
  els.btnToggleLibrary.addEventListener('click', () => setLibraryVisible(els.library.hidden));
  new ResizeObserver(() => {
    if (state.canvas.autoFit && !state.draggingNode && !state.panning) fitView();
  }).observe(els.viewport);

  els.btnNewFlow.addEventListener('click', () => {
    if (!saveBeforeSwitch()) return;
    loadFlow(newFlow('Новый сценарий'), { persisted: false, label: 'Черновик' });
    els.nameInput.focus();
    els.nameInput.select();
  });

  els.btnSaveFlow.addEventListener('click', () => {
    els.moreMenu.open = false;
    flushSave(true);
  });

  els.btnDuplicateFlow.addEventListener('click', () => {
    els.moreMenu.open = false;
    if (!saveBeforeSwitch()) return;
    try {
      const clean = copyFlow(state.flow);
      loadFlow(clean, { persisted: true, label: 'Сохранено' });
      showToast('Создана копия сценария');
    } catch (error) {
      showToast(error?.message || 'Не удалось создать копию', 'error');
    }
  });

  els.btnClearCanvas.addEventListener('click', () => {
    els.moreMenu.open = false;
    if (!state.flow.nodes.length && !state.flow.edges.length) return;
    pushUndo();
    state.flow.nodes = [];
    state.flow.edges = [];
    state.selectedNodeId = null;
    state.selectedEdgeKey = null;
    clearSimulationHighlights();
    scheduleSave();
    renderAll();
    showToast('Холст очищен');
  });

  els.btnDeleteFlow.addEventListener('click', () => {
    els.moreMenu.open = false;
    els.deleteDesc.textContent = `Сценарий «${state.flow.name || 'Без названия'}» будет удалён из локального списка.`;
    els.deleteModal.showModal();
  });

  els.btnConfirmDelete.addEventListener('click', () => {
    const id = state.flow.id;
    els.deleteModal.close('delete');
    try {
      deleteFlow(id);
    } catch (error) {
      showToast(error?.message || 'Не удалось удалить сценарий', 'error');
      return;
    }
    const remaining = getSavedFlowSummaries();
    if (remaining.length && loadSavedById(remaining[0].id)) {
      showToast('Сценарий удалён');
      return;
    }
    loadFlow(newFlow('Новый сценарий'), { persisted: false, label: 'Черновик' });
    showToast('Сценарий удалён');
  });

  els.btnUndo.addEventListener('click', undo);
  els.btnRedo.addEventListener('click', redo);

  els.btnAutoLayout.addEventListener('click', () => {
    if (!state.flow.nodes.length) return;
    pushUndo();
    arrange(state.flow);
    scheduleSave();
    renderAll();
    fitView();
    showToast('Автораскладка применена');
  });

  els.btnZoomIn.addEventListener('click', () => zoomBy(1.16));
  els.btnZoomOut.addEventListener('click', () => zoomBy(1 / 1.16));
  els.btnZoomReset.addEventListener('click', () => zoomBy(1 / state.canvas.zoom));
  els.btnFit.addEventListener('click', fitView);

  els.btnCloseInspector.addEventListener('click', () => {
    state.selectedNodeId = null;
    renderAll();
  });

  els.btnSimulate.addEventListener('click', () => runSimulation());
  els.btnExecute.addEventListener('click', openRunConfirmation);
  els.btnConfirmRun.addEventListener('click', executeRealFlow);

  els.consoleToggle.addEventListener('click', () => setConsoleOpen(els.consoleLogs.hidden));
  els.btnClearConsole.addEventListener('click', () => {
    els.consoleLogs.replaceChildren();
    clearSimulationHighlights();
    setConsoleStatus('Готов к проверке');
    renderAll();
  });

  // Import & Export modals
  els.btnOpenImport.addEventListener('click', () => {
    els.importTextarea.value = '';
    els.importFile.value = '';
    els.importError.hidden = true;
    els.importError.textContent = '';
    els.importModal.showModal();
  });
  els.btnCloseImport.addEventListener('click', () => els.importModal.close('cancel'));
  els.btnCancelImport.addEventListener('click', () => els.importModal.close('cancel'));

  els.importFile.addEventListener('change', async () => {
    const file = els.importFile.files?.[0];
    if (!file) return;
    els.importTextarea.value = '';
    if (file.size > 1024 * 1024) {
      els.importError.textContent = 'Выберите JSON до 1 МБ.';
      els.importError.hidden = false;
      return;
    }
    try {
      els.importTextarea.value = await file.text();
      els.importError.hidden = true;
    } catch {
      els.importError.textContent = 'Не удалось прочитать выбранный файл.';
      els.importError.hidden = false;
    }
  });

  els.btnConfirmImport.addEventListener('click', () => {
    const rawText = els.importTextarea.value.trim();
    if (!rawText) {
      els.importError.textContent = 'Вставьте JSON сценария или выберите файл.';
      els.importError.hidden = false;
      return;
    }
    try {
      if (new Blob([rawText]).size > 1024 * 1024) throw new Error('Размер JSON не должен превышать 1 МБ.');
      const parsed = JSON.parse(rawText);
      const imported = structure(parsed, { keepId: false });
      if (!saveBeforeSwitch()) throw new Error('Сначала сохраните открытый сценарий.');
      storeFlow(imported);
      els.importModal.close('import');
      loadFlow(imported, { persisted: true, label: 'Сохранено' });
      showToast(`Импортирован сценарий «${imported.name}»`);
    } catch (error) {
      els.importError.textContent = error instanceof SyntaxError ? 'Проверьте синтаксис JSON сценария.' : error.message;
      els.importError.hidden = false;
    }
  });

  els.btnOpenExport.addEventListener('click', () => {
    const payload = {
      id: state.flow.id,
      name: state.flow.name,
      nodes: state.flow.nodes,
      edges: state.flow.edges,
    };
    els.exportTextarea.value = JSON.stringify(payload, null, 2);
    els.exportModal.showModal();
  });
  els.btnCloseExport.addEventListener('click', () => els.exportModal.close('close'));

  els.btnCopyExport.addEventListener('click', async () => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(els.exportTextarea.value);
      } else {
        els.exportTextarea.select();
        document.execCommand?.('copy');
      }
      showToast('JSON скопирован');
    } catch {
      showToast('Не удалось скопировать JSON', 'error');
    }
  });

  els.btnDownloadExport.addEventListener('click', () => {
    const blob = new Blob([els.exportTextarea.value], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    const safeName = (state.flow.name || 'astra_flow').replace(/[^A-Za-zА-Яа-яЁё0-9_-]+/g, '_').slice(0, 60) || 'astra_flow';
    link.href = url;
    link.download = `${safeName}.json`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast('Файл JSON сохранён');
  });

  // Canvas interactions: pan, wheel zoom, drop from palette, node dragging, wire dragging
  els.viewport.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 && event.button !== 1) return;
    if (event.target.closest('.flow-node') || event.target.closest('.flow-edge')) return;
    if (state.connecting) {
      cancelConnection();
      return;
    }
    if (state.selectedNodeId || state.selectedEdgeKey) {
      state.selectedNodeId = null;
      state.selectedEdgeKey = null;
      renderAll();
    }
    state.panning = {
      pointerId: event.pointerId,
      startX: event.clientX - state.canvas.panX,
      startY: event.clientY - state.canvas.panY,
    };
    els.viewport.dataset.dragging = 'true';
    els.viewport.setPointerCapture?.(event.pointerId);
  });

  window.addEventListener('pointermove', (event) => {
    if (state.panning && event.pointerId === state.panning.pointerId) {
      state.canvas.autoFit = false;
      state.canvas.panX = event.clientX - state.panning.startX;
      state.canvas.panY = event.clientY - state.panning.startY;
      applyTransform();
      return;
    }
    if (state.draggingNode && event.pointerId === state.draggingNode.pointerId) {
      const drag = state.draggingNode;
      if (!drag.moved && Math.hypot(event.clientX - drag.startClientX, event.clientY - drag.startClientY) > 4) {
        drag.snapshotBefore = snapshot();
        drag.moved = true;
        state.canvas.autoFit = false;
      }
      if (!drag.moved) return;
      const node = state.flow.nodes.find((entry) => entry.id === drag.nodeId);
      if (!node) return;
      const pt = clientToCanvas(event.clientX, event.clientY);
      node.position.x = Math.round(pt.x - drag.offsetX);
      node.position.y = Math.round(pt.y - drag.offsetY);
      drag.cardEl.style.left = `${node.position.x}px`;
      drag.cardEl.style.top = `${node.position.y}px`;
      renderEdges();
      return;
    }
    if (state.connecting) {
      const pt = clientToCanvas(event.clientX, event.clientY);
      if (state.connecting.pointerId !== null) {
        const dist = Math.hypot(pt.x - state.connecting.origin.x, pt.y - state.connecting.origin.y);
        if (dist > 8) state.connecting.moved = true;
      }
      els.tempWire.setAttribute('d', bezierPath(state.connecting.origin.x, state.connecting.origin.y, pt.x, pt.y));
    }
  });

  function finishPointer(event) {
    if (state.panning && event.pointerId === state.panning.pointerId) {
      els.viewport.releasePointerCapture?.(event.pointerId);
      delete els.viewport.dataset.dragging;
      state.panning = null;
    }
    if (state.draggingNode && event.pointerId === state.draggingNode.pointerId) {
      const drag = state.draggingNode;
      state.draggingNode = null;
      if (drag.moved && event.type === 'pointercancel') {
        const node = state.flow.nodes.find(entry => entry.id === drag.nodeId);
        if (node) node.position = drag.snapshotBefore.nodes.find(entry => entry.id === drag.nodeId).position;
        state.canvas.autoFit = drag.autoFit;
        renderAll();
      } else if (drag.moved) {
        state.undo.push(drag.snapshotBefore);
        if (state.undo.length > MAX_HISTORY) state.undo.shift();
        state.redo.length = 0;
        updateHistoryButtons();
        scheduleSave();
      }
    }
    if (state.connecting && state.connecting.pointerId === event.pointerId) {
      if (event.type === 'pointercancel') {
        cancelConnection();
        return;
      }
      const wasDrag = state.connecting.moved;
      state.connecting.pointerId = null;
      if (wasDrag) {
        const under = document.elementFromPoint(event.clientX, event.clientY);
        const targetPort = under?.closest?.('.port-input');
        const targetNode = targetPort?.dataset.nodeId || under?.closest?.('.flow-node')?.dataset.nodeId;
        if (targetNode && targetNode !== state.connecting.fromId) {
          completeConnection(targetNode);
        } else {
          cancelConnection();
        }
      }
    }
  }
  window.addEventListener('pointerup', finishPointer);
  window.addEventListener('pointercancel', finishPointer);

  els.viewport.addEventListener('wheel', (event) => {
    event.preventDefault();
    const rect = els.viewport.getBoundingClientRect();
    const factor = event.deltaY < 0 ? 1.09 : 1 / 1.09;
    zoomBy(factor, event.clientX - rect.left, event.clientY - rect.top);
  }, { passive: false });

  els.viewport.addEventListener('dragover', (event) => {
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
  });

  els.viewport.addEventListener('drop', (event) => {
    event.preventDefault();
    const key = event.dataTransfer?.getData('application/x-astra-node') || event.dataTransfer?.getData('text/plain');
    if (!key || !Object.hasOwn(LIBRARY, key)) return;
    const pt = clientToCanvas(event.clientX, event.clientY);
    addNode(key, { x: pt.x - NODE_WIDTH / 2, y: pt.y - NODE_HEIGHT / 2 });
  });

  // Close <details id="flow-more"> when clicking outside
  document.addEventListener('pointerdown', (event) => {
    if (els.moreMenu.open && !els.moreMenu.contains(event.target)) {
      els.moreMenu.open = false;
    }
  });

  // Keyboard shortcuts
  document.addEventListener('keydown', (event) => {
    if (running || document.querySelector('dialog[open]')) return;
    const active = document.activeElement;
    const editingText = active && ['INPUT', 'TEXTAREA', 'SELECT'].includes(active.tagName);

    if (event.key === 'Escape') {
      if (state.connecting) {
        cancelConnection();
        return;
      }
      if (els.moreMenu.open) {
        els.moreMenu.open = false;
        return;
      }
      if (!editingText && (state.selectedNodeId || state.selectedEdgeKey)) {
        state.selectedNodeId = null;
        state.selectedEdgeKey = null;
        renderAll();
      }
      return;
    }

    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
      event.preventDefault();
      flushSave(true);
      return;
    }

    if (editingText) return;

    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
      event.preventDefault();
      if (event.shiftKey) redo();
      else undo();
      return;
    }

    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'y') {
      event.preventDefault();
      redo();
      return;
    }

    if (event.key === 'Delete' || event.key === 'Backspace') {
      if (state.selectedNodeId) {
        event.preventDefault();
        removeNode(state.selectedNodeId);
      } else if (state.selectedEdgeKey) {
        event.preventDefault();
        removeEdge(state.selectedEdgeKey);
      }
    }
  });

  window.addEventListener('storage', (event) => {
    if (event.key === 'astra_saved_theme') syncTheme(event.newValue);
    if (event.key === FLOW_STORAGE_KEY) renderSavedLists();
  });

  window.addEventListener('pagehide', () => {
    if (state.dirty) flushSave(false);
  });
  document.querySelector('.flow-back').addEventListener('click', event => {
    if (!saveBeforeSwitch()) event.preventDefault();
  });

  onPywebviewReady((bridge) => {
    api = bridge || null;
    updateStatus();
    if (api?.get_settings) {
      api.get_settings().then((settings) => {
        if (settings?.theme) syncTheme(settings.theme);
      }).catch(() => {});
    }
  });

  // Initial load from URL params or local library
  renderPalette();
  const params = new URLSearchParams(window.location.search);
  const flowParam = params.get('flow');
  const isNew = params.get('new') === '1';

  if (isNew || params.get('import') === '1') {
    loadFlow(newFlow('Новый сценарий'), { persisted: false, label: 'Черновик' });
    if (params.get('import') === '1') els.btnOpenImport.click();
  } else if (flowParam) {
    if (!loadSavedById(flowParam)) {
      const preset = openPreset(flowParam);
      if (preset) {
        loadFlow(preset, { persisted: false, label: 'Шаблон' });
      } else {
        loadFlow(newFlow('Новый сценарий'), { persisted: false, label: 'Черновик' });
        showToast('Сценарий не найден, создан новый');
      }
    }
  } else {
    let loaded = false;
    try {
      const store = getFlowLibrary();
      const targetId = store.activeId || getSavedFlowSummaries()[0]?.id;
      if (targetId) loaded = loadSavedById(targetId);
    } catch {
      setSaveState('Ошибка локального списка', true);
    }
    if (!loaded) {
      loadFlow(openPreset('scenario_morning') || newFlow(), { persisted: false, label: 'Шаблон' });
    }
  }

  window.flowEditor = {
    getState: () => structuredClone(state.flow),
    simulateAt: (date) => runSimulation(date),
    saveNow: () => flushSave(false),
  };
}

document.addEventListener('DOMContentLoaded', initFlowEditor, { once: true });
