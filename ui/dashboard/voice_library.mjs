const get = id => document.getElementById(id);
const sources = { local: 'На компьютере', fish: 'Fish Audio', elevenlabs: 'ElevenLabs' };
const local = [
  ['Silero · Xenia', 'Ксения', 'wave', 'xenia'],
  ['Silero · Baya', 'Бая', 'wave', 'baya'],
  ['Silero · Kseniya', 'Ксения', 'wave', 'kseniya'],
  ['Silero · Aidar', 'Айдар', 'wave', 'aidar'],
  ['Silero · Eugene', 'Евгений', 'wave', 'eugene'],
  ['По умолчанию', 'Автовыбор', 'chip', 'auto'],
];
// A missing reference means an explicit search, never an inferred voice match.
const picks = [
  ['Marvel', 'Джарвис', 'chip', '1517957baadd4526a52dab051ba6693b'],
  ['Marvel', 'Пятница', 'chip', 'a7f79baddd0146f2b4721e39c67d5426'],
  ['Marvel', 'Эдит', 'chip', 'f5e1902defc541a0bb67ce162e7fc568'],
  ['Marvel', 'Карен', 'chip'],
  ['Marvel', 'Альтрон', 'chip', '3549599db30e4fa89160467f966ad7c6'],
  ['Marvel', 'Вижн', 'chip'],
  ['Portal', 'GLaDOS', 'bot', '8990fc817f884542978e4034ade09c41'],
  ['MiSide', 'Мита', 'heart', '6dc11f3f67a543f6ad4537a4a347e224'],
  ['Atomic Heart', 'ХРАЗ', 'atom', 'a82cdcb5de79400fa0d4d4230032a67d'],
];
const paths = {
  chip:'M6 5h12q1 0 1 1v12q0 1-1 1H6q-1 0-1-1V6q0-1 1-1ZM9 9h6v6H9ZM8 2v3m4-3v3m4-3v3M8 19v3m4-3v3m4-3v3M2 8h3m-3 4h3m-3 4h3M19 8h3m-3 4h3m-3 4h3',
  wave:'M2 11v2M6 7v10M10 3v18M14 6v12M18 9v6M22 11v2',
  heart:'M12 21 3 11C-2 4 8 0 12 7 16 0 26 4 21 11Z',
  atom:'M12 11v2M12 2C5 2 5 22 12 22S19 2 12 2ZM3 7C0 13 18 23 21 17S6 1 3 7ZM3 17C6 23 24 13 21 7S0 11 3 17Z',
  bot:'M5 8h14q2 0 2 2v7q0 2-2 2H5q-2 0-2-2v-7q0-2 2-2ZM12 8V4H9M9 12v3m6-3v3M1 13h2m18 0h2',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6',
  home:'M3 10 12 3l9 7v11h-6v-7H9v7H3Z',
  flows:'M3 3h6v6H3ZM15 15h6v6h-6ZM9 6h6q3 0 3 3v6',
  model:'M12 3 3 8v9l9 5 9-5V8ZM3 8l9 5 9-5M12 13v9',
  ai:'M11 3Q12 11 20 12 12 13 11 21 10 13 2 12 10 11 11 3ZM19 2v5m-2.5-2.5h5',
  settings:'M4 7h4m4 0h8M4 17h8m4 0h4M12 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0Zm4 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z',
};
const svgNS = 'http://www.w3.org/2000/svg';
function icon(name) {
  const svg = document.createElementNS(svgNS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add('line-icon');
  const path = document.createElementNS(svgNS, 'path');
  path.setAttribute('d', paths[name]);
  svg.append(path);
  return svg;
}
export function decorate() {
  document.querySelectorAll('.nav-tab-btn').forEach(btn => btn.prepend(icon(btn.dataset.tab === 'voice' ? 'wave' : btn.dataset.tab)));
  const group = document.querySelector('.speech-mark g');
  for (let x = 4; x <= 256; x += 7) {
    const line = document.createElementNS(svgNS, 'path');
    const h = 1 + 32 * Math.exp(-(((x - 132) / 59) ** 2)) * (.15 + .85 * Math.cos(x / 18) ** 2);
    line.setAttribute('d', 'M' + x + ' ' + (38 - h) + 'v' + 2*h);
    group.append(line);
  }
}

const sourceOf = id => id.includes(':') ? id.split(':')[0] : 'local';
export function initLibrary(api, render, disconnect) {
  const select = get('voice-select');
  const dialog = get('voice-dialog');
  const grid = get('voice-grid');
  let access = {}, source = 'local', generation = 0, page = 1, query = '', mine = false;
  let pendingSearch = null;
  const can = id => sourceOf(id) === 'local' || (!access.offline && access[sourceOf(id)]?.enabled === true);
  const note = (message = '') => { get('library-status').textContent = message; };
  const present = id => Array.from(select.options).find(o => o.value === id);

  function refresh() {
    for (const opt of select.options) {
      if (opt.value.includes(':')) {
        opt.disabled = !can(opt.value);
        const match = picks.find(p => p[3] && 'fish:' + p[3] === opt.value);
        if (match) opt.text = 'Fish · ' + match[1];
        else if (opt.text === opt.value) opt.text = sources[sourceOf(opt.value)] + ' · ' + opt.value.split(':')[1].slice(0,8);
      }
    }
    for (const card of grid.children) card.setAttribute('aria-pressed', String(card.dataset.voice === select.value));
  }

  function choose(value, title) {
    if (!can(value)) return openAccess();
    if (!present(value)) select.add(new Option((source === 'fish' ? 'Fish' : 'ElevenLabs') + ' · ' + title, value));
    select.value = value;
    select.dispatchEvent(new Event('change'));
    get('voice-preview-status').textContent = '';
    note('Голос выбран. Прослушайте его или сохраните для ответов.');
  }

  function draw(rows) {
    grid.replaceChildren();
    for (const [group, title, glyph, ref] of rows) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'voice-card';
      btn.disabled = source !== 'local' && access.offline === true;
      const tile = document.createElement('span');
      tile.className = 'voice-tile';
      tile.append(icon(glyph));
      const label = document.createElement('span');
      const small = document.createElement('small'), name = document.createElement('strong');
      small.textContent = group;
      name.textContent = title;
      label.append(small, name);
      btn.append(tile, label);
      if (ref) {
        const id = source === 'local' ? ref : source + ':' + ref;
        btn.dataset.voice = id;
        btn.title = group + ' · ' + title;
        btn.onclick = () => choose(id, title);
      } else {
        btn.append(icon('search'));
        btn.title = 'Искать в Fish Audio — ' + title;
        btn.onclick = () => {
          get('fish-query').value = title;
          get('fish-mine').checked = false;
          find(1, true);
        };
      }
      grid.append(btn);
    }
    refresh();
  }

  function show(next) {
    generation++;
    pendingSearch = null;
    source = next;
    const fish = source === 'fish', cloud = source !== 'local';
    for (const btn of document.querySelectorAll('[data-voice-source]')) {
      btn.setAttribute('aria-pressed', String(btn.dataset.voiceSource === source));
    }
    get('fish-search').hidden = !fish;
    get('manual-voice').hidden = !cloud;
    get('fish-pager').hidden = true;
    get('voice-keys').hidden = !cloud;
    const locked = cloud && access.offline === true;
    get('voice-keys').disabled = locked;
    for (const field of [...get('fish-search').elements, ...get('manual-voice').elements]) {
      field.disabled = locked;
    }
    get('voice-keys').textContent = access[source]?.enabled ? 'Управление ключом' : 'Подключить ключ';
    get('library-title').textContent = fish ? 'Из библиотеки Fish Audio' : cloud ? 'Голос ElevenLabs' : 'Локальные голоса';
    get('library-note').textContent = fish ? 'Лупа открывает поиск. Для синтеза нужны интернет и ключ. У части голосов возможен акцент.' :
      cloud ? 'Вставьте Voice ID из библиотеки ElevenLabs. Озвучка использует Flash v2.5.' :
      'Пять голосов Silero работают без интернета. При первом синтезе новой фразы загрузка займёт несколько секунд.';
    get('manual-voice-id').value = '';
    draw(fish ? picks : cloud ? [] : local);
    note(cloud && access.offline ? 'Автономный запуск. Откройте run.bat, чтобы подключить облако.' : '');
  }

  function openAccess() {
    if (access.offline) return note('В автономном режиме облако выключено. Для подключения запустите run.bat.');
    const info = access[source];
    if (!info) return note('Управление ключами недоступно. Перезапустите приложение.');
    get('access-title').textContent = sources[source];
    get('access-info').textContent = 'Windows зашифрует ключ для вашей учётной записи. Текст для озвучки' +
      (source === 'fish' ? ' и поисковые запросы' : '') + ' получит ' + sources[source] + '. Возможны списания по вашему тарифу.';
    get('voice-key').value = '';
    get('voice-key').placeholder = info.saved ? 'Ключ сохранён. Введите новый для замены' : 'Введите API-ключ';
    get('voice-enabled').checked = info.enabled;
    get('voice-forget').hidden = !info.saved;
    get('access-feedback').textContent = '';
    dialog.showModal();
  }

  async function saveAccess(forget) {
    if (get('access-save').disabled) return;
    const origin = source;
    const key = get('voice-key').value.trim();
    get('voice-key').value = '';
    get('access-save').disabled = get('voice-forget').disabled = true;
    try {
      const result = await api.set_voice_access(origin, !forget && get('voice-enabled').checked, forget ? '' : key, forget);
      if (result.error) {
        get('access-feedback').textContent = result.error;
        return;
      }
      access = result;
      dialog.close();
      if (!access[origin].enabled) {
        const fallback = disconnect(origin);
        if (!can(select.value)) select.value = fallback;
      }
      if (source === origin) show(origin);
      render();
      note(forget ? 'Ключ удалён.' : access[origin].enabled ? 'Ключ сохранён. Доступ разрешён.' : 'Облачный доступ выключен.');
    } catch {
      get('access-feedback').textContent = 'Не удалось изменить доступ.';
    } finally {
      get('access-save').disabled = get('voice-forget').disabled = false;
    }
  }

  async function find(number, reset = false) {
    if (access.offline || !access.fish?.enabled) return openAccess();
    const title = reset ? get('fish-query').value.trim() : query;
    const own = reset ? get('fish-mine').checked : mine;
    const signature = JSON.stringify([title, number, own]);
    if (signature === pendingSearch) return;
    pendingSearch = signature;
    const request = ++generation;
    note('Загружаю каталог…');
    try {
      const data = await api.search_fish_voices(title, number, own);
      if (request !== generation) return;
      if (data.error) return note(data.error);
      const rows = data.items.filter(v => /^[a-f0-9]{32}$/.test(v.id));
      query = title;
      mine = own;
      page = data.page;
      draw(rows.map(v => [v.author || 'Fish Audio', v.title, 'wave', v.id]));
      get('fish-pager').hidden = false;
      get('fish-page').textContent = String(page);
      get('fish-prev').disabled = page <= 1;
      get('fish-next').disabled = !data.more;
      get('library-title').textContent = mine ? 'Мои голоса Fish Audio' : 'Каталог Fish Audio';
      get('library-note').textContent = '';
      note(rows.length ? '' : 'Голосов не найдено. Попробуйте другое название.');
    } catch {
      if (request === generation) note('Каталог недоступен. Проверьте подключение.');
    } finally {
      if (request === generation) pendingSearch = null;
    }
  }

  document.querySelectorAll('[data-voice-source]').forEach(btn => { btn.onclick = () => show(btn.dataset.voiceSource); });
  get('fish-search').onsubmit = e => { e.preventDefault(); find(1, true); };
  get('fish-reset').onclick = () => { get('fish-search').reset(); show('fish'); };
  get('fish-next').onclick = () => find(page + 1);
  get('fish-prev').onclick = () => find(page - 1);
  get('voice-keys').onclick = openAccess;
  get('access-close').onclick = () => dialog.close();
  dialog.onclose = () => { get('voice-key').value = ''; };
  get('access-form').onsubmit = e => { e.preventDefault(); saveAccess(false); };
  get('voice-forget').onclick = () => saveAccess(true);
  get('manual-voice').onsubmit = e => {
    e.preventDefault();
    const id = get('manual-voice-id').value.trim();
    if (source === 'fish' ? !/^[a-f0-9]{32}$/.test(id) : !/^[A-Za-z0-9_-]{1,128}$/.test(id)) return note('Проверьте ID голоса.');
    choose(source + ':' + id, id.slice(0, 10));
  };
  show('local');
  api.get_voice_access?.().then(result => { access = result; show(source); render(); }).catch(() => note('Нет доступа к настройкам ключа.'));
  return { can, refresh, showSelected: () => show(sourceOf(select.value)) };
}
