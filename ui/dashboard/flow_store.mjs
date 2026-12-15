import { structure } from './flow_graph.mjs';

export const FLOW_STORAGE_KEY = 'astra_flows_v1';
const emptyLibrary = () => ({ version: 1, activeId: '', flows: [] });
const libraryError = 'Не удалось прочитать библиотеку сценариев. Данные не изменены.';

export function getFlowLibrary() {
  try {
    const raw = localStorage.getItem(FLOW_STORAGE_KEY);
    if (raw === null) return emptyLibrary();
    const data = JSON.parse(raw);
    if (data?.version !== 1 || !Array.isArray(data.flows)) throw new Error();
    const ids = new Set();
    for (const flow of data.flows) {
      if (typeof flow?.id !== 'string' || !/^[a-zA-Z0-9_-]{1,80}$/.test(flow.id) || ids.has(flow.id)
        || typeof flow.name !== 'string' || !Array.isArray(flow.nodes) || !Array.isArray(flow.edges)) throw new Error();
      ids.add(flow.id);
    }
    return data;
  } catch {
    throw new Error(libraryError);
  }
}

function writeLibrary(data) {
  try {
    localStorage.setItem(FLOW_STORAGE_KEY, JSON.stringify(data));
  } catch {
    throw new Error('Не удалось сохранить сценарии. Проверьте свободное место и доступ к хранилищу.');
  }
}

export function getSavedFlowSummaries(library = getFlowLibrary()) {
  return library.flows
    .map(flow => ({ id: flow.id, name: flow.name, updatedAt: Number(flow.updatedAt) || 0, nodeCount: flow.nodes.length, edgeCount: flow.edges.length }))
    .sort((a, b) => b.updatedAt - a.updatedAt);
}

export function storeFlow(flow) {
  const store = getFlowLibrary();
  const index = store.flows.findIndex(({ id }) => id === flow.id);
  const record = { ...flow, updatedAt: Date.now() };
  if (index < 0) store.flows.push(record);
  else store.flows[index] = record;
  store.activeId = flow.id;
  writeLibrary(store);
  return record.updatedAt;
}

export function focusFlow(id) {
  const store = getFlowLibrary();
  if (store.activeId === id) return;
  store.activeId = id;
  writeLibrary(store);
}

function savedRecord(store, id, expectedTime) {
  const record = store.flows.find(flow => flow.id === id);
  if (!record || (expectedTime !== undefined && (Number(record.updatedAt) || 0) !== expectedTime)) {
    throw new Error('Сценарий уже изменён или удалён. Проверьте список.');
  }
  return record;
}

export function renameFlow(id, name, expectedTime) {
  const store = getFlowLibrary();
  const record = savedRecord(store, id, expectedTime);
  const title = name.trim();
  if (!title || title.length > 90) throw new Error('Введите название до 90 символов.');
  record.name = title;
  record.updatedAt = Date.now();
  writeLibrary(store);
}

export function copyFlow(original) {
  const store = getFlowLibrary();
  const copy = structure(original);
  const names = new Set(store.flows.map(flow => flow.name));
  let index = 1;
  const base = copy.name;
  do {
    const suffix = index === 1 ? ' (копия)' : ' (копия ' + index + ')';
    copy.name = base.slice(0, 90 - suffix.length).trimEnd() + suffix;
    index++;
  } while (names.has(copy.name));
  storeFlow(copy);
  return copy;
}

export function deleteFlow(id, expectedTime) {
  const store = getFlowLibrary();
  if (expectedTime !== undefined) savedRecord(store, id, expectedTime);
  store.flows = store.flows.filter((flow) => flow.id !== id);
  if (store.activeId === id) store.activeId = store.flows.reduce((best, flow) => !best || flow.updatedAt > best.updatedAt ? flow : best, null)?.id || '';
  writeLibrary(store);
}
