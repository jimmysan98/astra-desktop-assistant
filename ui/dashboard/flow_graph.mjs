import { isExecutablePath, isWebUrl } from './action_targets.mjs';

export const NODE_WIDTH = 208;
export const NODE_HEIGHT = 96;
export const MAX_NODES = 96;
export const MAX_EDGES = 192;

export const TYPES = {
  trigger: { name: 'Триггер', group: 'Триггеры', note: 'Начало сценария' },
  condition: { name: 'Условие', group: 'Условия', note: 'Ветви «Да» и «Нет»' },
  action: { name: 'Действие', group: 'Действия', note: 'Следующий шаг' },
};

const text = (key, label, value, props = {}) => ({ key, label, value, control: 'text', ...props });
const number = (key, label, value, min, max) => ({ key, label, value, control: 'number', min, max });
const select = (key, label, value, options) => ({ key, label, value, control: 'select', options });
const metric = () => select('metric', 'Показатель', 'cpu', { cpu: 'CPU', ram: 'RAM', gpu: 'GPU' });
const threshold = () => number('threshold', 'Порог, %', 80, 0, 100);
const operation = () => select('operator', 'Сравнение', '>', { '>': 'Больше', '>=': 'Не меньше', '<': 'Меньше', '<=': 'Не больше', '==': 'Равно', '!=': 'Не равно' });

export const LIBRARY = {
  on_hotkey: { type: 'trigger', category: 'system', action: 'on_hotkey', title: 'Сочетание клавиш', icon: 'keys', fields: [text('shortcut', 'Сочетание клавиш', 'Ctrl+Alt+A')] },
  interval: { type: 'trigger', category: 'system', action: 'interval', title: 'Интервал', icon: 'clock', fields: [number('seconds', 'Интервал, с', 60, 1, 86400)] },
  telemetry_threshold: { type: 'trigger', category: 'telemetry', action: 'telemetry_threshold', title: 'Порог нагрузки', icon: 'activity', fields: [metric(), threshold()] },
  voice_command: { type: 'trigger', category: 'speech', action: 'voice_command', title: 'Голосовая команда', icon: 'mic', fields: [text('phrase', 'Фраза', 'рабочий режим')] },
  process_running: { type: 'condition', category: 'system', action: 'process_running', title: 'Процесс запущен', icon: 'activity', fields: [text('process_name', 'Имя процесса', 'astra.exe')] },
  time_range: { type: 'condition', category: 'system', action: 'time_range', title: 'Период времени', icon: 'clock', fields: [text('start', 'С', '09:00', { control: 'time' }), text('end', 'До', '18:00', { control: 'time' })] },
  telemetry_condition: { type: 'condition', category: 'telemetry', action: 'telemetry_threshold', title: 'Проверить нагрузку', icon: 'activity', fields: [metric(), operation(), threshold()] },
  variable_equals: { type: 'condition', category: 'utility', action: 'variable_equals', title: 'Сравнить значение', icon: 'condition', fields: [text('var_name', 'Переменная', 'status'), text('expected', 'Ожидаемое значение', 'ok', { control: 'value' })] },
  speak: { type: 'action', category: 'speech', action: 'speak', title: 'Озвучить фразу', icon: 'wave', fields: [text('text', 'Текст', 'Доброе утро!', { control: 'textarea', maxLength: 4096 })] },
  check_hardware: { type: 'action', category: 'telemetry', action: 'check_hardware', title: 'Получить телеметрию', icon: 'activity', fields: [] },
  open_url: { type: 'action', category: 'browser', action: 'open_url', title: 'Открыть сайт', icon: 'globe', fields: [text('url', 'Адрес HTTP или HTTPS', 'https://example.org', { control: 'url', maxLength: 2048 })] },
  notification: { type: 'action', category: 'system', action: 'notification', title: 'Уведомление', icon: 'bell', fields: [text('title', 'Заголовок', 'Астра'), text('message', 'Сообщение', 'Сценарий выполнен.', { control: 'textarea' })] },
  launch_app: { type: 'action', category: 'system', action: 'launch_app', title: 'Открыть приложение', icon: 'app', fields: [text('path', 'Путь к EXE без аргументов', 'notepad.exe', { maxLength: 320 })] },
  delay: { type: 'action', category: 'utility', action: 'delay', title: 'Подождать', icon: 'clock', fields: [number('milliseconds', 'Задержка, мс', 1000, 0, 60000)] },
};

const definitions = new Map(Object.values(LIBRARY).map((entry) => [`${entry.type}:${entry.action}`, entry]));
const idPattern = /^[A-Za-z0-9_-]{1,80}$/;
const timePattern = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
const isObject = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const userName = (name) => typeof name === 'string' ? name.trim().slice(0, 90) : '';

export function pluralRu(count, one, few, many) {
  const mod10 = count % 10;
  const mod100 = count % 100;
  if (mod10 === 1 && mod100 !== 11) return `${count} ${one}`;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return `${count} ${few}`;
  return `${count} ${many}`;
}

export function newId(prefix) {
  return `${prefix}-${crypto.randomUUID()}`;
}

export function definition(node) {
  return definitions.get(`${node.type}:${node.action}`);
}

export function makeNode(key, position = { x: 0, y: 0 }) {
  const { type, category, action, title, fields } = LIBRARY[key];
  return { id: newId('node'), type, category, action, title, params: Object.fromEntries(fields.map((field) => [field.key, field.value])), position };
}

// Choose a free slot near the visible center without moving hand-placed nodes.
export function freePosition(nodes, center) {
  const dx = NODE_WIDTH + 32;
  const dy = NODE_HEIGHT + 38;
  const free = ({ x, y }) => Math.abs(x) <= 100000 && Math.abs(y) <= 100000 &&
    nodes.every(({ position: p }) => Math.abs(x - p.x) >= dx || Math.abs(y - p.y) >= dy);
  const desired = { x: Math.round(center.x), y: Math.round(center.y) };
  if (free(desired)) return desired;
  const candidates = [];
  for (const { position: p } of nodes) {
    for (const [x, y] of [[p.x, p.y + dy], [p.x + dx, p.y], [p.x - dx, p.y], [p.x, p.y - dy]]) {
      if (free({ x, y })) candidates.push({ x, y });
    }
  }
  const distance = p => ((p.x - desired.x) / dx) ** 2 + ((p.y - desired.y) / dy) ** 2;
  return candidates.sort((a, b) => distance(a) - distance(b))[0] || null;
}

export function newFlow(name = 'Новый сценарий') {
  return { id: newId('flow'), name: userName(name) || 'Новый сценарий', nodes: [], edges: [] };
}

const sampleNode = (id, template, params, x, y) => {
  const { type, category, action, title, fields } = LIBRARY[template];
  return { id, type, category, action, title, params: { ...Object.fromEntries(fields.map((field) => [field.key, field.value])), ...params }, position: { x, y } };
};
const link = (from, to, handle = 'default') => ({ from, to, handle });

const presets = {
  scenario_morning: {
    name: 'Утренний брифинг',
    description: 'Проверить нагрузку на компьютер и озвучить приветствие.',
    icon: 'sun',
    nodes: [sampleNode('start', 'on_hotkey', {}, 0, 0), sampleNode('metrics', 'check_hardware', {}, 0, 132), sampleNode('greeting', 'speak', { text: 'Доброе утро! Рабочий стол готов.' }, 0, 264)],
    edges: [link('start', 'metrics'), link('metrics', 'greeting')],
  },
  flow_work_mode: {
    name: 'Рабочий режим',
    description: 'Проверить, запущена ли программа, и выбрать ответ по результату.',
    icon: 'app',
    nodes: [sampleNode('start', 'voice_command', {}, 0, 0), sampleNode('running', 'process_running', {}, 0, 132), sampleNode('greeting', 'speak', { text: 'Готова, можем начинать.' }, -134, 278), sampleNode('notify', 'notification', { message: 'Астра работает в фоне.' }, 134, 278)],
    edges: [link('start', 'running'), link('running', 'greeting', 'true'), link('running', 'notify', 'false')],
  },
  flow_guard: {
    name: 'Контроль нагрузки',
    description: 'Предупредить голосом, если загрузка процессора выше 80%.',
    icon: 'activity',
    nodes: [sampleNode('start', 'interval', { seconds: 30 }, 0, 0), sampleNode('metrics', 'check_hardware', {}, 0, 117), sampleNode('threshold', 'telemetry_condition', {}, 0, 234), sampleNode('warning', 'speak', { text: 'Процессор загружен больше чем на 80 процентов.' }, -134, 360), sampleNode('wait', 'delay', { milliseconds: 250 }, 134, 360)],
    edges: [link('start', 'metrics'), link('metrics', 'threshold'), link('threshold', 'warning', 'true'), link('threshold', 'wait', 'false')],
  },
};

const presetAliases = { morning: 'scenario_morning', work: 'flow_work_mode', guard: 'flow_guard' };
export const PRESETS = Object.entries(presets).map(([id, preset]) => ({
  id, name: preset.name, icon: preset.icon, description: preset.description, nodeCount: preset.nodes.length,
}));

export function openPreset(id) {
  const key = Object.hasOwn(presetAliases, id) ? presetAliases[id] : id;
  if (!Object.hasOwn(presets, key)) return null;
  const { name, nodes, edges } = structuredClone(presets[key]);
  return { ...newFlow(name), nodes, edges };
}

function cleanParams(raw, template) {
  const params = isObject(raw) ? raw : {};
  if (raw !== undefined && !isObject(raw)) throw new Error('Параметры узла должны быть объектом.');
  if ((template.action === 'launch_app' && !Object.hasOwn(params, 'path'))
    || (template.action === 'open_url' && !Object.hasOwn(params, 'url'))) {
    throw new Error('Укажите цель действия в файле сценария.');
  }
  const optional = template.action === 'variable_equals' ? ['operator', 'actual'] :
    template.action === 'check_hardware' ? ['metrics'] : template.action === 'speak' ? ['voice_id'] : [];
  const keys = new Set([...template.fields.map(({ key }) => key), ...optional]);
  if (Object.keys(params).some((key) => !keys.has(key))) throw new Error(`У узла «${template.title}» есть неподдерживаемые параметры.`);

  const clean = {};
  for (const field of template.fields) {
    const value = Object.hasOwn(params, field.key) ? params[field.key] : field.value;
    if (field.control === 'number') {
      if (typeof value !== 'number' || !Number.isFinite(value)) throw new Error(`Поле «${field.label}» должно быть числом.`);
    } else if (field.control === 'value') {
      if (value !== null && !['string', 'number', 'boolean'].includes(typeof value)) throw new Error(`Недопустимое значение поля «${field.label}».`);
    } else if (typeof value !== 'string' || value.length > (field.maxLength || 512)) {
      throw new Error(`Недопустимый текст поля «${field.label}».`);
    }
    if (field.options && !Object.hasOwn(field.options, value)) throw new Error(`Недопустимый вариант поля «${field.label}».`);
    clean[field.key] = value;
  }

  if (Object.hasOwn(params, 'voice_id')) {
    const voice = params.voice_id;
    if (typeof voice !== 'string' || voice.length > 160) throw new Error('Недопустимый идентификатор голоса.');
    clean.voice_id = voice;
  }
  if (Object.hasOwn(params, 'metrics')) {
    if (!Array.isArray(params.metrics) || params.metrics.length > 3 || params.metrics.some((value) => !['cpu', 'ram', 'gpu'].includes(value))) {
      throw new Error('Показатели телеметрии должны быть CPU, RAM или GPU.');
    }
    clean.metrics = [...params.metrics];
  }
  if (template.action === 'variable_equals') {
    if (Object.hasOwn(params, 'operator')) {
      if (!['==', '!='].includes(params.operator)) throw new Error('Допустимы только «равно» и «не равно».');
      clean.operator = params.operator;
    }
    if (Object.hasOwn(params, 'actual')) {
      if (params.actual !== null && !['string', 'number', 'boolean'].includes(typeof params.actual)) throw new Error('Тестовое значение переменной должно быть простым значением.');
      clean.actual = params.actual;
    }
  }
  return clean;
}

function nodeIssue(node) {
  const template = definition(node);
  for (const field of template.fields) {
    const value = node.params[field.key];
    if (field.control === 'number') {
      if (!Number.isFinite(value) || value < field.min || value > field.max) return `«${field.label}» должно быть от ${field.min} до ${field.max}.`;
    } else if (field.control === 'time') {
      if (!timePattern.test(value)) return `Заполните «${field.label}» в формате ЧЧ:ММ.`;
    } else if (field.control !== 'value' && !value.trim()) return `Заполните «${field.label}».`;
  }
  if (node.action === 'open_url' && !isWebUrl(node.params.url)) {
    return 'Укажите полный адрес HTTP или HTTPS без имени пользователя и пароля.';
  }
  if (node.action === 'launch_app' && !isExecutablePath(node.params.path, { systemApps: true })) {
    return 'Укажите один полный путь к EXE без аргументов.';
  }
  return '';
}

export function issues(flow) {
  return flow.nodes.flatMap((node) => {
    const message = nodeIssue(node);
    return message ? [{ id: node.id, title: node.title, message }] : [];
  });
}

export function structure(raw, { keepId = false } = {}) {
  if (!isObject(raw) || !Array.isArray(raw.nodes) || !Array.isArray(raw.edges)) throw new Error('Нужен JSON сценария с массивами nodes и edges.');
  if (raw.nodes.length > MAX_NODES || raw.edges.length > MAX_EDGES) throw new Error('Сценарий слишком большой для редактора.');
  const ids = new Set();
  const nodes = raw.nodes.map((input, index) => {
    if (!isObject(input) || typeof input.id !== 'string' || !idPattern.test(input.id) || ids.has(input.id)) {
      throw new Error(`Узел №${index + 1} должен иметь уникальный идентификатор.`);
    }
    ids.add(input.id);
    if ((Object.hasOwn(input, 'params') && Object.hasOwn(input, 'config')) || input.params === null
      || (Object.hasOwn(input, 'subtype') && Object.hasOwn(input, 'action') && input.subtype !== input.action)
      || (Object.hasOwn(input, 'error_policy') && !['stop', 'continue'].includes(input.error_policy))) {
      throw new Error('Проверьте параметры, действие и политику ошибки узла №' + (index + 1) + '.');
    }
    const type = input.type === 'flow_control' ? 'action' : input.type;
    let action = input.action ?? input.subtype;
    if (action === 'speak_tts') action = 'speak';
    if (type === 'trigger' && action === 'check_hardware') action = 'telemetry_threshold';
    const template = definition({ type, action });
    if (!template || (input.type === 'flow_control' && action !== 'delay')) throw new Error(`Узел №${index + 1} не входит в библиотеку Astra.`);
    const position = input.position || { x: 0, y: index * (NODE_HEIGHT + 34) };
    if (![position.x, position.y].every((value) => Number.isFinite(value) && Math.abs(value) <= 100000)) throw new Error(`У узла №${index + 1} неверные координаты.`);
    const node = {
      id: input.id,
      type,
      category: template.category,
      action,
      title: userName(input.title) || template.title,
      params: cleanParams(input.params ?? input.config, template),
      position: { x: Math.round(position.x), y: Math.round(position.y) },
    };
    if (['stop', 'continue'].includes(input.error_policy)) node.error_policy = input.error_policy;
    return node;
  });
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const seen = new Set();
  const edges = raw.edges.map((edge, index) => {
    const from = byId.get(edge?.from);
    const to = byId.get(edge?.to);
    if (!from || !to || to.type === 'trigger' || from === to) throw new Error(`У связи №${index + 1} недопустимые узлы.`);
    let handle = (edge.handle ?? edge.fromPort ?? 'default');
    if (typeof handle !== 'string') throw new Error(`У связи №${index + 1} неверная ветвь.`);
    handle = handle.toLowerCase();
    if (from.type === 'condition' && handle === 'default') handle = 'true';
    if (!outputs(from).includes(handle)) throw new Error(`У связи №${index + 1} неверная ветвь.`);
    const key = `${from.id}:${handle}:${to.id}`;
    if (seen.has(key)) throw new Error('Сценарий содержит повторяющуюся связь.');
    seen.add(key);
    return link(from.id, to.id, handle);
  });
  const flow = { id: keepId && idPattern.test(raw.id) ? raw.id : newId('flow'), name: userName(raw.name) || 'Импортированный сценарий', nodes, edges };
  if (!layers(flow)) throw new Error('Сценарий содержит цикл.');
  return flow;
}

export function outputs(node) {
  return node.type === 'condition' ? ['true', 'false'] : ['default'];
}

export function connect(flow, from, to, handle) {
  const origin = flow.nodes.find((node) => node.id === from);
  const target = flow.nodes.find((node) => node.id === to);
  if (!origin || !target || from === to || target.type === 'trigger' || !outputs(origin).includes(handle)) return 'Выберите вход другого узла.';
  if (flow.edges.length >= MAX_EDGES) return 'Достигнут предел связей в сценарии.';
  if (flow.edges.some((edge) => edge.from === from && edge.to === to && edge.handle === handle)) return 'Такая связь уже есть.';
  if (!layers({ nodes: flow.nodes, edges: [...flow.edges, link(from, to, handle)] })) return 'Связь образовала бы цикл.';
  flow.edges.push(link(from, to, handle));
  return '';
}

export function layers(flow) {
  const depth = new Map(flow.nodes.map(({ id }) => [id, 0]));
  const remaining = new Map(depth);
  const children = new Map(flow.nodes.map(({ id }) => [id, []]));
  for (const edge of flow.edges) {
    remaining.set(edge.to, remaining.get(edge.to) + 1);
    children.get(edge.from).push(edge);
  }
  const queue = flow.nodes.filter(({ id }) => !remaining.get(id)).map(({ id }) => id);
  for (let cursor = 0; cursor < queue.length; cursor++) {
    const id = queue[cursor];
    for (const edge of children.get(id).sort((left, right) => Number(left.handle === 'false') - Number(right.handle === 'false'))) {
      const target = edge.to;
      depth.set(target, Math.max(depth.get(target), depth.get(id) + 1));
      remaining.set(target, remaining.get(target) - 1);
      if (!remaining.get(target)) queue.push(target);
    }
  }
  if (queue.length !== flow.nodes.length) return null;
  const grouped = [];
  for (const id of queue) (grouped[depth.get(id)] ??= []).push(id);
  return grouped;
}

export function arrange(flow) {
  const nodes = new Map(flow.nodes.map((node) => [node.id, node]));
  const groups = layers(flow);
  if (!groups) return;
  for (const [y, group] of groups.entries()) {
    for (const [x, id] of group.entries()) nodes.get(id).position = { x: (x - (group.length - 1) / 2) * (NODE_WIDTH + 62), y: y * (NODE_HEIGHT + 50) };
  }
}

export function summary(node) {
  const p = node.params;
  switch (node.action) {
    case 'interval': return `Каждые ${p.seconds} с`;
    case 'telemetry_threshold': return `${p.metric.toUpperCase()} ${p.operator || '>'} ${p.threshold}%`;
    case 'time_range': return `${p.start} — ${p.end}`;
    case 'variable_equals': return `${p.var_name} ${p.operator === '!=' ? '≠' : '='} ${p.expected}`;
    case 'delay': return `${p.milliseconds} мс`;
    case 'check_hardware': return 'CPU, RAM, GPU';
    case 'notification': return p.message;
    default: return p.shortcut ?? p.phrase ?? p.process_name ?? p.text ?? p.url ?? p.path ?? '';
  }
}

function simulateCondition(node, mode, date) {
  if (mode === 'true' || mode === 'false') return mode === 'true';
  const p = node.params;
  if (node.action === 'time_range') {
    const minute = date.getHours() * 60 + date.getMinutes();
    const parse = (value) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3));
    const a = parse(p.start), b = parse(p.end);
    return a <= b ? minute >= a && minute <= b : minute >= a || minute <= b;
  }
  if (node.action === 'variable_equals' && Object.hasOwn(p, 'actual')) return p.operator === '!=' ? p.actual !== p.expected : p.actual === p.expected;
  return false;
}

export function simulate(flow, mode = 'auto', date = new Date()) {
  const incoming = new Set(flow.edges.map((edge) => edge.to));
  const nodes = new Map(flow.nodes.map((node) => [node.id, node]));
  const triggers = flow.nodes.filter((node) => node.type === 'trigger');
  const queue = (triggers.length ? triggers : flow.nodes.filter((node) => !incoming.has(node.id))).map((node) => node.id);
  const visited = new Set();
  const steps = [];
  const links = new Set();
  while (queue.length) {
    const id = queue.shift();
    if (visited.has(id)) continue;
    visited.add(id);
    const node = nodes.get(id);
    const branch = node.type === 'condition' ? String(simulateCondition(node, mode, date)) : 'default';
    steps.push({ id, title: node.title, branch });
    for (const edge of flow.edges.filter((edge) => edge.from === id && edge.handle === branch)) {
      queue.push(edge.to);
      links.add(edge);
    }
  }
  return { steps, links };
}
