const get = (id) => document.getElementById(id);
const SVG = 'http://www.w3.org/2000/svg';
const icons = {
  home: 'm3 10 9-7 9 7v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1zM9 16h6',
  desktop: 'M3 5h18v14H3zM3 9h18M9 9v10',
  commands: 'M4 6h16M4 12h11M4 18h6',
  workshop: 'M4 10v10h16V10M3 10l2-5h14l2 5M3 10q2.5 4 4.5 0 2.5 4 4.5 0 2.5 4 4.5 0 2.5 4 4.5 0M10 20v-5h4v5',
  settings: 'M4 7h4m4 0h8M4 17h8m4 0h4M12 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0Zm4 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z',
  sidebar: 'M3 4h18v16H3zM9 4v16',
  panel: 'M3 4h18v16H3zM15 4v16',
  edit: 'm14 5 5 5M6 14l1 4 4-1L21 7l-5-5zM12 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-6',
  plus: 'M12 5v14M5 12h14',
  trash: 'M3 6h18M9 6V3h6v3M7 6l1 14h8l1-14M10 10v6m4-6v6',
  globe: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm0 0c-5 4-5 14 0 18 5-4 5-14 0-18ZM3 12h18',
  document: 'M6 3h7l5 5v13H6zM13 3v5h5M9 13h6m-6 4h6',
  briefcase: 'M3 7h18v13H3zM8 7V4h8v3M3 13h18M10 12v3h4v-3',
  mic: 'M9 6a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v3m-3 0h6',
  send: 'm3 10 18-7-7 18-3-8zM11 13 21 3',
  stop: 'M6 6h12v12H6z',
  arrow: 'M5 12h14m-6-6 6 6-6 6',
  prev: 'm14 5-7 7 7 7',
  next: 'm10 5 7 7-7 7',
  chip: 'M6 6h12v12H6zM9 9h6v6H9zM9 3v3m6-3v3M9 18v3m6-3v3M3 9h3m-3 6h3M18 9h3m-3 6h3',
  weather: 'M8 4V2M4 6 2 4m10 2 2-2M6 13a4 4 0 0 1 6-6m-6 6a4 4 0 0 1 3.8-3h.4a5 5 0 0 1 9.2 2.2 3.5 3.5 0 0 1-.4 7H7a3 3 0 0 1-.9-5.9',
  refresh: 'M20 11a8 8 0 0 0-14-5L3 9m0-5v5h5m-4 4a8 8 0 0 0 14 5l3-3m-5 0h5v5',
  search: 'M10 4a6 6 0 1 0 0 12 6 6 0 0 0 0-12Zm5 11 5 5',
  wave: 'M2 11v2m4-6v10m4-14v18m4-15v12m4-9v6m4-4v2',
  model: 'm12 3-8 4.5v9l8 4.5 8-4.5v-9zM4 7.5l8 4.5 8-4.5m-8 4.5v9',
  spark: 'M12 2c1 7 3 9 10 10-7 1-9 3-10 10C11 15 9 13 2 12c7-1 9-3 10-10Z',
  profile: 'M12 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM4 21v-2c0-3 3-5 8-5s8 2 8 5v2',
  chat: 'M4 4h16v12H9l-5 4zM8 8h8m-8 4h5',
  link: 'm10 14 4-4m-6 7-1 1a3 3 0 0 1-4-4l4-4a3 3 0 0 1 4 0m2 4a3 3 0 0 0 4 0l4-4a3 3 0 0 0-4-4l-1 1',
  tasks: 'M5 4h14v16H5zM8 9l1 1 2-2m2 2h3m-8 5 1 1 2-2m2 2h3',
  calendar: 'M4 6h16v14H4zM4 10h16M8 4v4m8-4v4m-8 6h2m4 0h2m-8 3h2',
  note: 'M5 4h14v11l-5 5H5zM14 20v-5h5M8 8h8m-8 4h6',
  music: 'M9 17V5l11-2v12M9 9l11-2M9 17a3.5 2.8 0 1 1-7 1.2A3.5 2.8 0 0 1 9 17Zm11-2a3.5 2.8 0 1 1-7 1.2A3.5 2.8 0 0 1 20 15Z',
  play: 'M7 4l13 8-13 8z',
  quieter: 'M3 9h4l5-4v14l-5-4H3zM16 9q3 3 0 6',
  louder: 'M3 9h4l5-4v14l-5-4H3zM16 9q3 3 0 6m3-9q6 6 0 12',
  mute: 'M3 9h4l5-4v14l-5-4H3zM16 9l6 6m0-6-6 6',
  playPause: 'M4 5l10 7L4 19zM17 6v12M21 6v12',
  skipBack: 'M5 5v14m14-14L8 12l11 7z',
  skipNext: 'M19 5v14M5 5l11 7L5 19z',
  close: 'M6 6l12 12M6 18 18 6',
  external: 'M6 18 18 6M7 6h11v11',
  folder: 'M3 18V6q0-2 2-2h5l2 3h7q2 0 2 2v9q0 2-2 2H5q-2 0-2-2ZM3 11h18',
  grid: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z',
  sun: 'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M12 7a5 5 0 1 1 0 10 5 5 0 1 1 0-10Z',
  flow: 'M3 4h7v5H3zm11 11h7v5h-7zM6.5 9v6q0 2.5 2.5 2.5h5',
  palette: 'M12 3a9 9 0 1 0 0 18c5 0-2-6 4-6h2a4 4 0 0 0 3-4A9 9 0 0 0 12 3ZM7 12v.5m2-5v.5m5-1v.5m3 2v.5',
  code: 'm7 6-5 6 5 6m10-12 5 6-5 6M14 4l-4 16',
  game: 'M8 6h8q4 0 5 6t-1 6q-1 1-5-3H9q-4 4-5 3-2 0-1-6t5-6ZM6 11h4M8 9v4m7-2v.3m2-2v.3',
  check: 'm4 12 5 5L20 6',
  copy: 'M9 9h11v12H9zM5 16H3V3h12v2',
  cloud: 'M7 18a4 4 0 1 1 .25-8 6 6 0 0 1 11.6 1A3.6 3.6 0 0 1 18 18H7Z',
  headset: 'M3 14v-3a9 9 0 0 1 18 0v6q0 4-4 4h-4M3 12h4v6H5q-2 0-2-2ZM21 12h-4v6h4Z',
  micOff: 'M3 3l18 18M9 9v3a3 3 0 0 0 5 2M10 4a3 3 0 0 1 5 2v3M5 11a7 7 0 0 0 11 6m3-6v2M12 19v3',
};

export function icon(name) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add('astra-icon');
  const path = document.createElementNS(SVG, 'path');
  path.setAttribute('d', icons[name]);
  svg.append(path);
  return svg;
}

export function decorateHome() {
  document.querySelectorAll('[data-icon]').forEach((part) => part.append(icon(part.dataset.icon)));
  for (const name of ['tasks', 'notes', 'calendar']) {
    const card = document.querySelector(`[data-widget="${name}"]`);
    const title = card.querySelector('.card-title');
    const marker = document.createElement('span');
    marker.className = 'widget-icon';
    marker.append(icon(name === 'notes' ? 'note' : name));
    const label = document.createElement('div');
    label.className = 'widget-title';
    title.before(label);
    label.append(marker, title);
  }
}

// One static layer of pen outlines. Redrawn only for a new viewport or theme.
const doodles = {
  star: 'M49 6 59 35 91 31 68 53 80 84 51 68 26 88 32 57 7 39 39 33Z',
  sparkle: 'M50 7C53 35 63 44 91 49 64 54 54 64 48 92 45 65 34 56 8 51 35 45 45 33 50 7Z M82 20v15m-7-7h15',
  moon: 'M73 9C32 6 12 42 27 72 37 91 61 96 79 83 43 77 37 32 73 9Z',
  cup: 'M13 40Q39 42 72 38L66 82Q59 88 23 86 16 82 13 40ZM72 45C104 38 96 71 68 69M30 30C19 21 39 17 30 8m20 22C39 19 59 13 51 4',
  wave: 'M8 51C23 29 29 74 47 54 60 37 65 31 76 46 82 52 88 60 96 52',
  note: 'M37 76V23l45-11v52M38 39l44-12M37 76C36 86 11 91 11 80c0-10 24-16 26-4Zm45-12c-1 11-24 16-25 7-2-9 23-17 25-7Z',
  orbit: 'M74 67C100 23 52 3 29 22 3 43 14 78 37 86 69 97 83 57 60 47 49 42 38 55 47 64m31-41 9-7M17 83l-7 8',
  heart: 'M49 86C42 77 12 53 10 36 8 17 34 12 49 32 64 12 87 15 90 34 94 51 56 82 49 86Z',
  marks: 'M18 62l16-22M14 43l23 19m11 0 16-22M45 43l24 17m11-1 13-19m-16 2 20 18',
  dots: 'M15 60h.1m30-10h.1m31-11h.1',
};
const placements = [
  ['star', .055, .151, 58, -.22], ['moon', .146, .119, 48, .22], ['sparkle', .275, .158, 52, -.28],
  ['cup', .098, .301, 68, .15], ['note', .223, .321, 35, -.07], ['wave', .856, .226, 91, -.04],
  ['marks', .953, .142, 52, -.49], ['sparkle', .895, .429, 59, .11], ['wave', .973, .304, 55, .31],
  ['orbit', -.012, .637, 103, -.05], ['cup', .205, .496, 62, -.18], ['marks', .099, .563, 41, -.22],
  ['heart', .928, .685, 44, -.29], ['star', .763, .821, 51, .1], ['heart', .079, .86, 35, -.17],
  ['moon', .172, .866, 61, .39], ['note', .279, .878, 51, -.18], ['dots', .956, .536, 44, -.12],
  ['wave', .864, .901, 63, .02], ['sparkle', .062, .429, 30, -.17], ['marks', .837, .602, 29, .08],
];

export function createDeskArt() {
  const canvas = get('desk-art');
  const context = canvas.getContext('2d');
  if (!context) return { show() {}, refresh() {} };

  const app = get('app-container');
  let key = '';
  let frame = null;
  let paths;
  function draw() {
    frame = null;
    if (canvas.hidden || document.hidden) return;
    const { clientWidth: width, clientHeight: height } = app;
    const ratio = Math.min(window.devicePixelRatio || 1, 1.25);
    const theme = document.documentElement.dataset.theme;
    const next = `${width}:${height}:${ratio}:${theme}`;
    if (!width || !height || next === key) return;
    key = next;
    paths ??= Object.fromEntries(Object.entries(doodles).map(([name, path]) => [name, new Path2D(path)]));
    canvas.width = Math.ceil(width * ratio);
    canvas.height = Math.ceil(height * ratio);
    context.scale(ratio, ratio);
    const color = getComputedStyle(document.documentElement).getPropertyValue('--text-secondary').trim();
    const scale = Math.max(.66, Math.min(1.17, width / 940));
    context.lineCap = 'round';
    context.lineJoin = 'round';
    context.strokeStyle = color;
    for (const [index, [name, x, y, size, rotation]] of placements.entries()) {
      const ink = .24 + (index % 4) * .043;
      context.save();
      context.translate(width * x, height * y);
      context.rotate(rotation);
      context.scale(size * scale / 100, size * scale / 100);
      context.translate(-50, -50);
      context.globalAlpha = ink * .28;
      context.lineWidth = name === 'dots' ? 9 : 6;
      context.stroke(paths[name]);
      context.translate(-1.45, .95);
      context.globalAlpha = ink;
      context.lineWidth = name === 'dots' ? 4 : 2.6;
      context.stroke(paths[name]);
      context.restore();
    }
  }

  function refresh() {
    if (canvas.hidden || document.hidden || frame !== null) return;
    frame = requestAnimationFrame(draw);
  }

  window.addEventListener('resize', refresh);
  document.addEventListener('visibilitychange', refresh);
  return {
    refresh,
    show(view) {
      canvas.hidden = view !== 'home' && view !== 'desktop';
      if (canvas.hidden && frame !== null) {
        cancelAnimationFrame(frame);
        frame = null;
      }
      refresh();
    },
  };
}

const weatherFormat = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1, signDisplay: 'exceptZero' });

export function initHomeWidgets(selectTab) {
  const refresh = get('weather-refresh');
  const mediaButtons = document.querySelectorAll('[data-media]');
  const media = get('media-feedback');
  let api;
  let city = '';
  let shownCity = '';
  let weatherBusy = false;
  let mediaBusy = false;

  function setMediaBusy(busy) {
    mediaBusy = busy;
    for (const button of mediaButtons) button.disabled = busy || !api?.media_key;
  }

  for (const button of mediaButtons) button.addEventListener('click', async () => {
    if (mediaBusy || !api?.media_key) return;
    setMediaBusy(true);
    try {
      if (await api.media_key(button.dataset.media) !== true) throw new Error();
      media.textContent = 'Команда отправлена плееру';
      media.dataset.tone = 'success';
    } catch {
      media.textContent = 'Не удалось управлять плеером';
      media.dataset.tone = 'error';
    } finally {
      setMediaBusy(false);
    }
  });

  function setWeather(result) {
    if (!result || typeof result !== 'object') return;
    if (result.error) {
      get('weather-description').textContent = result.error;
      return;
    }
    shownCity = typeof result.city === 'string' ? result.city : city;
    get('weather-city').textContent = shownCity;
    const temperature = result.temperature;
    get('weather-temperature').textContent = Number.isFinite(temperature) ? `${weatherFormat.format(temperature)}°` : '—';
    get('weather-description').textContent = typeof result.description === 'string' && result.description || 'Описание недоступно';
  }

  window.addEventListener('astra-profile', ({ detail }) => {
    const name = typeof detail?.name === 'string' ? detail.name.trim() : '';
    get('home-greeting').textContent = name ? `Привет, ${name}!` : 'Привет!';
    get('home-profile-name').textContent = name || 'Профиль';
    const nextCity = detail?.auto_city ? 'Город по IP' : typeof detail?.city === 'string' ? detail.city.trim() : '';
    if (nextCity === city) return;
    city = nextCity;
    if (shownCity === city) return;
    get('weather-city').textContent = city;
    get('weather-temperature').textContent = '—';
    get('weather-description').textContent = city ? 'Нажмите «Проверить погоду».' : 'Укажите город в профиле.';
  });
  window.addEventListener('astra-weather', ({ detail }) => setWeather(detail));

  async function checkWeather() {
    if (weatherBusy || !api?.get_weather) return;
    weatherBusy = true;
    refresh.disabled = true;
    get('weather-description').textContent = 'Запрашиваю погоду…';
    try {
      setWeather(await api.get_weather());
    } catch {
      get('weather-description').textContent = 'Не удалось проверить погоду.';
    } finally {
      weatherBusy = false;
      refresh.disabled = false;
    }
  }

  refresh.addEventListener('click', checkWeather);
  get('home-weather-trigger').addEventListener('click', () => {
    selectTab('desktop', true);
    checkWeather();
  });
  initWidgetOrder();
  return { connect(bridge) {
    api = bridge;
    setMediaBusy(false);
    if (!api?.media_key) media.textContent = 'Управление плеером недоступно';
    refresh.disabled = !api?.get_weather;
    if (refresh.disabled) get('weather-description').textContent = 'Погода недоступна.';
  } };
}

function initWidgetOrder() {
  const grid = get('desktop-widgets');
  const arrange = get('desktop-arrange');
  const widgets = new Map(Array.from(grid.children, (card) => [card.dataset.widget, card]));
  const ids = [...widgets.keys()];
  const controls = new Map();
  const storageKey = 'astra_desktop_order';
  let moving = null;
  let editing = false;
  let order = ids;

  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    if (Array.isArray(saved)) order = [...new Set([...saved.filter((id) => widgets.has(id)), ...ids])];
  } catch {
    // The built-in order is available when browser storage is blocked.
  }

  function update() {
    for (const [index, id] of order.entries()) {
      if (grid.children[index] !== widgets.get(id)) grid.insertBefore(widgets.get(id), grid.children[index]);
      controls.get(id).previous.disabled = index === 0;
      controls.get(id).next.disabled = index === order.length - 1;
    }
  }

  function move(id, index) {
    const current = order.indexOf(id);
    if (current < 0 || current === index || index < 0 || index >= order.length) return;
    order = order.filter((item) => item !== id);
    order.splice(index, 0, id);
    update();
    try {
      localStorage.setItem(storageKey, JSON.stringify(order));
      get('desktop-feedback').textContent = '';
    } catch {
      get('desktop-feedback').textContent = 'Порядок виджетов доступен до закрытия окна.';
    }
  }

  for (const [id, card] of widgets) {
    const bar = document.createElement('div');
    bar.className = 'widget-order';
    bar.hidden = true;
    const title = card.querySelector('h2').textContent;
    const buildMove = (glyph, text, shift) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'home-icon-button';
      button.title = `${title} · ${text}`;
      button.setAttribute('aria-label', button.title);
      button.append(icon(glyph));
      button.addEventListener('click', () => {
        move(id, order.indexOf(id) + shift);
        if (button.disabled) bar.querySelector('button:not(:disabled)')?.focus();
        else button.focus();
      });
      return button;
    };
    const previous = buildMove('prev', 'переместить раньше', -1);
    const next = buildMove('next', 'переместить позже', 1);
    controls.set(id, { bar, next, previous });
    bar.append(previous, next);
    card.prepend(bar);
  }

  arrange.addEventListener('click', () => {
    editing = !editing;
    grid.dataset.arranging = String(editing);
    arrange.setAttribute('aria-pressed', String(editing));
    arrange.lastElementChild.textContent = editing ? 'Готово' : 'Расположение';
    for (const [id, card] of widgets) {
      card.draggable = editing;
      controls.get(id).bar.hidden = !editing;
    }
  });
  grid.addEventListener('dragstart', (event) => {
    const card = event.target.closest('[data-widget]');
    if (!editing || !card || !event.dataTransfer) return;
    moving = card.dataset.widget;
    card.dataset.dragging = 'true';
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('text/plain', moving);
  });
  grid.addEventListener('dragover', (event) => {
    if (!moving || !event.target.closest('[data-widget]')) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
  });
  grid.addEventListener('drop', (event) => {
    if (!moving) return;
    event.preventDefault();
    const target = event.target.closest('[data-widget]');
    if (target) move(moving, order.indexOf(target.dataset.widget));
    endDrag();
  });
  grid.addEventListener('dragend', endDrag);
  function endDrag() {
    if (moving) delete widgets.get(moving).dataset.dragging;
    moving = null;
  }
  update();
}
