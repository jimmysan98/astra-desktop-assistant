// Static markup only. Keys are write-only; remote content is always plain text.
export async function initPreferences(api) {
  const root = document.getElementById('preferences');
  if (!root || !api?.get_profile || root.dataset.ready) return;
  root.dataset.ready = 'yes';
  root.innerHTML = `
    <style>
    #preferences {display:grid;gap:16px;margin:16px 0 30px;min-width:0}
    #preferences .pref-grid {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));gap:14px;align-items:start}
    #preferences section {display:grid;gap:13px;margin:0;width:100%;min-width:0;padding:22px;box-sizing:border-box}
    #preferences label,#preferences p,#preferences output {font: 13px/1.5 var(--font-sans);color:var(--text-secondary);margin:0}
    #preferences label {display:grid;gap:6px;min-width:0}
    #preferences .pref-row,#preferences label:has([type=checkbox]) {display:flex;gap:8px;align-items:center;flex-wrap:wrap}
    #preferences :is(input:not([type=checkbox]),select,textarea) {width:100%;min-width:0;max-width:100%;box-sizing:border-box}
    #preferences :is(input:not([type=checkbox],[type=range]),select,textarea) {font:14px/1.45 var(--font-sans);padding:10px 12px;border:1px solid var(--border-subtle);background:var(--panel-highlight);border-radius:10px;color:var(--text-primary)}
    #preferences option {background:#22232c;color:#fff}
    #preferences button {padding:9px 12px;font-size:13px}
    #preferences pre {white-space:pre-wrap;overflow-wrap:anywhere;max-height:12rem;overflow:auto;font-size:12px}
    #preferences [hidden] {display:none!important}
    #preferences .pref-save {position:sticky;bottom:5px;z-index:2;padding:10px;border-radius:15px;background:var(--bg-primary,#202128);border:1px solid var(--border-subtle)}
    #preferences [data-error=yes] {color:#eb8188}
    #preferences .pref-signal {height:8px;background:var(--panel-highlight);border-radius:4px;overflow:hidden;border:1px solid var(--border-subtle)}
    #pf-level {display:block;height:100%;transform-origin:left;transform:scaleX(0);background:var(--accent-cyan);border-radius:inherit;transition:transform .08s linear,background-color .15s ease}
    #pf-level[data-speaking="yes"] {background:#56c6a1}
    #pf-level[data-state="recognizing"] {background:#e8b35c}
    #pf-level[data-state="error"] {background:#eb8188}
    #preferences .pref-mic-head {display:flex;align-items:center;justify-content:space-between;gap:10px}
    #pf-level-pct {font-variant-numeric:tabular-nums;font-size:12px;color:var(--text-secondary)}
    #pf-mic-device {font-size:12px;color:var(--text-muted,var(--text-secondary))}
    #pf-ai {grid-template-columns:minmax(0,1fr);container:chat-model / inline-size}
    #pf-cloud:not([hidden]) {display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
    #pf-providers {display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:7px}
    @container chat-model (max-width:550px) {#pf-providers {grid-template-columns:repeat(2,minmax(0,1fr))}}
    #pf-ai :is(#pf-providers,#pf-catalog) button {
      display:flex;align-items:center;gap:9px;min-width:0;min-height:40px;padding:8px 10px;
      text-align:left;border-radius:10px;border:1px solid var(--border-subtle);cursor:pointer;
      background:var(--panel-highlight);color:var(--text-primary);font:600 13px/1.3 var(--font-sans);
      overflow-wrap:anywhere
    }
    #pf-ai :is(#pf-providers,#pf-catalog) button::before {
      content:"";flex:none;width:10px;height:10px;border-radius:50%;border:1px solid var(--text-muted)
    }
    #pf-ai :is(#pf-providers,#pf-catalog) button[aria-current=true] {
      background:var(--accent-cyan-dim);border-color:var(--accent-cyan);color:var(--accent-cyan)
    }
    #pf-ai :is(#pf-providers,#pf-catalog) button[aria-current=true]::before {
      background:var(--accent-cyan);border-color:var(--accent-cyan);box-shadow:inset 0 0 0 2px var(--bg-obsidian)
    }
    #pf-ai :is(#pf-providers,#pf-catalog) button:enabled:is(:hover,:focus-visible) {border-color:var(--accent-cyan)}
    #pf-ai #pf-providers button:disabled {cursor:default;opacity:.7}
    #pf-ai #pf-catalog {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(212px,100%),1fr));gap:5px;max-height:152px;overflow-y:auto;padding:2px}
    #pf-ai #pf-catalog button {min-height:32px;font-weight:500}
    #pf-ai #pf-catalog button span {white-space:nowrap;text-overflow:ellipsis;overflow:hidden}
    #pf-ai #pf-list:not([hidden]) {display:grid;gap:6px}
    #pf-ai .pref-key {display:flex;gap:8px;align-items:end;flex-wrap:wrap}
    #pf-ai .pref-key label {flex:1 1 175px}
    #pf-ai #pf-catalog-note {flex:1 1 155px;overflow-wrap:anywhere}
    #pf-ai #pf-local {line-height:1.65}
    #preferences:has(#pf-ai:not([hidden]),#pf-speech:not([hidden])) .pref-save {position:static}
    #pf-mic-info {min-height:20px;font-weight:500}
    #pf-mic-info[data-state="speaking"] {color:#56c6a1}
    #pf-mic-info[data-state="recognizing"] {color:#e8b35c}
    #preferences .pref-row {row-gap:8px}
    #preferences .pref-row > button {min-height:35px}
    #preferences label:has(input[type=checkbox]) {display:grid;grid-template-columns:auto minmax(0,1fr);cursor:pointer}
    #preferences input[type=checkbox] {width:16px;height:16px;accent-color:var(--accent-cyan)}
    #preferences section {min-width:0;max-width:none}
    #pf-records summary {cursor:pointer;font-weight:600}
    #pf-records[open] summary {margin-bottom:10px}
    #pf-record-list {list-style:none;padding:0;max-height:260px;overflow:auto}
    #pf-record-list li {display:flex;align-items:center;gap:8px;justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--border-subtle)}
    #pf-record-list span {min-width:0;overflow-wrap:anywhere;white-space:pre-wrap}
    #pf-record-list button {flex:none}
    </style>
    <div class="pref-grid">
      <section class="settings-section-card control-card">
        <h2 class="settings-card-title">Общение</h2>
        <label>Как к вам обращаться<input id="pf-name" placeholder="Ваше имя" maxlength="60"></label>
        <label>Характер Астры<textarea id="pf-persona" placeholder="Отвечай кратко, с лёгкой иронией. Обращайся на ты." rows="3" maxlength="1000"></textarea></label>
        <label><input id="pf-memory" type="checkbox"> Использовать память для ответов</label>
        <p>Астра учитывает до 8 последних вопросов и ответов выбранного чата. Игровой режим хранит отдельный контекст. Скажите «Запомни, что я люблю джаз», чтобы сохранить запись и для других чатов.</p>
        <p>Вопросы и выполненные команды сохраняются в SQLite на компьютере. Скажите «Покажи мои последние запросы» или «Найди в истории Байкал». При включённой памяти облачная модель получает контекст выбранного чата и подходящие заметки. Удалить чат можно в его заголовке.</p>
        <details id="pf-records" hidden>
          <summary>Что запомнила Астра</summary>
          <label>Записи<select id="pf-record-scope"><option value="user">Обычные чаты</option><option value="game">Игровой режим</option></select></label>
          <p id="pf-record-status" role="status"></p>
          <ul id="pf-record-list"></ul>
          <div class="pref-row">
            <button type="button" class="clay-btn" id="pf-record-prev">Назад</button>
            <button type="button" class="clay-btn" id="pf-record-next">Далее</button>
          </div>
        </details>
        <label>Папка для команды «Найди файл…»<input id="pf-folder" placeholder="По умолчанию — папка пользователя"></label>
      </section>
      <section class="settings-section-card control-card" id="pf-speech">
        <h2 class="settings-card-title">Голосовое общение</h2>
        <label>Имя ассистента<input id="pf-wake_name" maxlength="40" placeholder="Астра" value="Астра"></label>
        <label><input id="pf-wake_only" type="checkbox"> Реагировать только на обращение по имени</label>
        <p id="pf-example"></p>
        <label><span>Пауза в конце фразы · <output id="pf-pause-value" for="pf-pause_ms"></output></span>
          <input type="range" id="pf-pause_ms" min="400" max="3000" step="100" value="1200">
        </label>
        <p>Если Астра отвечает до конца вопроса, увеличьте паузу. Для быстрых команд её можно сократить.</p>
        <label>Микрофон<select id="pf-microphone"><option value="">Устройство по умолчанию</option></select></label>
        <p id="pf-mic-device"></p>
        <div class="pref-mic-head">
          <output id="pf-mic-info" role="status" data-state="off">Микрофон выключен</output>
          <output id="pf-level-pct" aria-hidden="true">0%</output>
        </div>
        <div class="pref-signal" id="pf-signal-meter" role="meter" aria-label="Уровень входного сигнала микрофона" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><span id="pf-level"></span></div>
        <div class="pref-row">
          <button class="clay-btn" type="button" id="pf-listen">Включить микрофон</button>
          <button class="clay-btn" type="button" id="pf-devices">Обновить список</button>
        </div>
        <p>Чтобы применить выбор, сохраните профиль или включите микрофон.</p>
        <label><span>Громкость Астры · <output id="pf-gain"></output></span><input type="range" min="0" max="100" id="pf-volume"></label>
      </section>
      <section class="settings-section-card control-card" id="pf-ai">
        <h2 class="settings-card-title">Модель чата</h2>
        <input type="hidden" id="pf-provider" value="none" disabled>
        <div id="pf-providers" role="group" aria-label="Провайдер чата">
          <button type="button" data-provider="none">Без ИИ</button>
          <button type="button" data-provider="deepseek">DeepSeek</button>
          <button type="button" data-provider="gemini">Google Gemini</button>
          <button type="button" data-provider="openai">OpenAI GPT</button>
          <button type="button" data-provider="anthropic">Claude</button>
          <button type="button" data-provider="xai">Grok</button>
          <button type="button" data-provider="qwen">Qwen</button>
          <button type="button" data-provider="openrouter">OpenRouter</button>
        </div>
        <p id="pf-local">Команды и озвучка работают без модели чата. Для диалога выберите провайдера, сохраните его ключ и выберите модель.</p>
        <div id="pf-cloud" hidden>
          <div class="pref-key">
            <label>API-ключ<input type="password" autocomplete="new-password" id="pf-secret"></label>
            <button class="clay-btn" id="pf-add">Сохранить ключ</button>
            <button class="clay-btn" id="pf-clear">Удалить ключ</button>
          </div>
          <div class="pref-row">
            <button class="clay-btn" id="pf-refresh" type="button">Загрузить каталог</button>
            <p role="status" id="pf-catalog-note"></p>
          </div>
          <label id="pf-manual">Модель чата<input id="pf-model" maxlength="256" spellcheck="false" autocomplete="off" placeholder="Выберите из каталога или введите ID модели"></label>
          <div id="pf-deepseek-pc" class="pref-row" hidden>
            <button class="clay-btn" type="button" id="pf-flash">Выбрать deepseek-flash</button>
            <p>В чате Flash получает изображения при отправке вложений и при облачном разборе экрана. Другие модели DeepSeek получают распознанный текст и локальные описания. Для управления ПК нужно отдельное разрешение на снимки выбранного окна.</p>
          </div>
          <div id="pf-list" hidden>
            <input type="search" id="pf-filter" autocomplete="off" aria-label="Поиск моделей" placeholder="Найти модель по названию">
            <div id="pf-catalog" role="group" aria-label="Модели провайдера"></div>
          </div>
          <p>После сохранения профиля провайдер получит сообщения, персонализацию и подходящие записи включённой памяти.</p>
        </div>
        <p id="pf-offline" hidden>Автономный запуск. Доступны команды и локальный голос. Для чата запустите run.bat.</p>
      </section>
      <section class="settings-section-card control-card">
        <h2 class="settings-card-title">Интернет и погода</h2>
        <label><input type="checkbox" id="pf-web"> Разрешить поиск, погоду и удалённый MCP</label>
        <label>Город<input id="pf-city" placeholder="Например, Ташкент"></label>
        <label><input type="checkbox" id="pf-auto_city"> Определять город по IP через ipwho.is</label>
        <p>Погода от Open-Meteo. Поиск без ключа обращается к русской Википедии. Для поиска по всему интернету добавьте ключ Brave Search.</p>
        <label>Brave Search API<input type="password" autocomplete="new-password" id="pf-brave"></label>
        <div class="pref-row"><button class="clay-btn" id="pf-add-brave">Сохранить ключ</button><button class="clay-btn" id="pf-clear-brave">Удалить</button></div>
        <button class="clay-btn" id="pf-weather">Проверить погоду</button>
      </section>
      <section class="settings-section-card control-card">
        <h2 class="settings-card-title">Подключение MCP</h2>
        <label>Streamable HTTP · адрес без ключей<input id="pf-mcp_url" placeholder="http://127.0.0.1:8000/mcp"></label>
        <label>Разрешённые инструменты через запятую<input id="pf-mcp_tools" placeholder="list_notes, find_note"></label>
        <p>Сохраните профиль перед проверкой. Вызов передаёт параметры серверу и может изменить данные.</p>
        <button class="clay-btn" id="pf-check">Проверить подключение</button>
        <label>Имя инструмента<input id="pf-tool"></label>
        <label>Параметры JSON<textarea id="pf-args" rows="2">{}</textarea></label>
        <button class="clay-btn" id="pf-call">Вызвать вручную</button>
        <pre id="pf-result" role="status"></pre>
      </section>
    </div>
    <div class="pref-row pref-save"><button class="clay-btn clay-btn-accent" id="pf-save">Сохранить профиль</button>
    <output id="pf-status" role="status"></output></div>`;
  const el = id => root.querySelector('#pf-' + id);
  const status = (s, error=false) => {
    el('status').textContent = s;
    el('status').dataset.error = error ? 'yes' : 'no';
  };
  const send = (name,detail) => window.dispatchEvent(new CustomEvent('astra-'+name,{detail}));
  const bind = (id, action) => {
    const btn = el(id);
    btn.type = 'button';
    btn.onclick = async () => {
      btn.disabled = true;
      status('Подождите…');
      try { await action(); }
      catch (e) { status(e instanceof Error ? e.message : 'Не удалось выполнить запрос', true); }
      finally { btn.disabled = false; }
    };
  };
  function check(result) {
    if (result.error) throw new Error(result.error);
    return result;
  }
  const {keys = {}, offline, native, ...profile} = check(await api.get_profile());
  if (api.memory_records && api.forget_record) {
    const details = el('records'), list = el('record-list'), select = el('record-scope');
    const note = el('record-status'), prev = el('record-prev'), next = el('record-next');
    let page = 0, revision = 0;
    details.hidden = false;
    async function loadRecords(offset) {
      const current = ++revision, scope = select.value;
      list.replaceChildren();
      prev.hidden = next.hidden = true;
      if (!details.open) return;
      note.textContent = 'Загружаю записи…';
      try {
        const {records, more} = check(await api.memory_records(scope, offset));
        if (current !== revision) return;
        if (!records.length && offset) return loadRecords(offset - 10);
        page = offset;
        prev.hidden = !page;
        next.hidden = !more;
        note.textContent = records.length ? 'Удаление записи не меняет историю чатов.' : 'Здесь появятся записи по просьбе «Запомни…».';
        for (const record of records) {
          const row = document.createElement('li'), text = document.createElement('span');
          text.textContent = record.text;
          const remove = document.createElement('button');
          remove.type = 'button';
          remove.className = 'clay-btn';
          remove.textContent = 'Забыть';
          remove.onblur = () => { remove.textContent = 'Забыть'; };
          remove.onclick = async () => {
            if (remove.textContent === 'Забыть') {
              remove.textContent = 'Удалить?';
              return;
            }
            remove.disabled = true;
            try {
              check(await api.forget_record(scope, record.id, record.text));
              if (current === revision) await loadRecords(page);
            } catch {
              if (current === revision) note.textContent = 'Не удалось удалить запись. Откройте список заново.';
            }
          };
          row.append(text, remove);
          list.append(row);
        }
      } catch {
        if (current === revision) note.textContent = 'Не удалось загрузить записи.';
      }
    }
    details.ontoggle = select.onchange = () => loadRecords(0);
    prev.onclick = () => loadRecords(page - 10);
    next.onclick = () => loadRecords(page + 10);
  }
  const provider = () => el('provider').value;
  const catalogs = new Map();
  const drafts = new Map();
  let activeProvider = '', catalogRequest = 0;
  const providerButtons = [...el('providers').querySelectorAll('button')];
  function markModel() {
    for (const button of el('catalog').children) {
      button.setAttribute('aria-current', String(button.textContent === el('model').value.trim()));
    }
  }
  function filterCatalog() {
    const choices = catalogs.get(provider()) || [];
    const query = el('filter').value.trim().toLowerCase();
    const found = choices.filter(id => id.toLowerCase().includes(query));
    el('catalog').replaceChildren(...found.slice(0, 60).map(id => {
      const button = document.createElement('button');
      button.type = 'button';
      const name = document.createElement('span');
      name.textContent = button.title = id;
      button.append(name);
      button.onclick = () => {
        el('model').value = id;
        markModel();
        status('Модель выбрана. Сохраните профиль.');
      };
      return button;
    }));
    markModel();
    catalogNote(!found.length ? 'Нет совпадений. Проверьте название или введите ID.' :
      found.length > 60 ? 'Первые 60 из ' + found.length + '. Уточните поиск.' : 'Моделей в списке · ' + found.length);
  }
  function catalogNote(message, error = false) {
    el('catalog-note').textContent = message;
    el('catalog-note').dataset.error = error ? 'yes' : 'no';
  }
  function updateKeys(){
    el('secret').placeholder = keys[provider()] ? 'Ключ сохранён' : 'Ключ провайдера';
    el('brave').placeholder = keys.brave ? 'Ключ сохранён' : 'Ключ для веб-поиска';
    el('clear').hidden = !keys[provider()];
    el('add').textContent = keys[provider()] ? 'Заменить ключ' : 'Сохранить ключ';
  }
  function renderCatalog() {
    const id = provider();
    const choices = catalogs.get(id) || [];
    el('list').hidden = !choices.length || offline;
    el('filter').value = '';
    el('filter').hidden = choices.length < 7;
    el('catalog').replaceChildren();
    if (id === 'none' || offline) return;
    el('refresh').disabled = !keys[id] || !api.list_models;
    el('refresh').textContent = catalogs.has(id) ? 'Обновить каталог' : 'Загрузить каталог';
    catalogNote(!keys[id] ? 'Сначала сохраните API-ключ.' :
      choices.length ? 'Доступно моделей · ' + choices.length :
      'Загрузите список или укажите ID вручную.');
    if (choices.length) filterCatalog();
  }
  function switchModel() {
    ++catalogRequest;
    if (activeProvider && activeProvider !== 'none') drafts.set(activeProvider, el('model').value);
    activeProvider = provider();
    for (const button of providerButtons) {
      button.disabled = Boolean(offline);
      button.setAttribute('aria-current', String(button.dataset.provider === activeProvider));
    }
    const local = activeProvider === 'none';
    el('cloud').hidden = local || offline;
    el('deepseek-pc').hidden = offline || activeProvider !== 'deepseek';
    el('local').hidden = !local || offline;
    el('secret').value = '';
    el('model').value = local ? '' : drafts.get(activeProvider) ??
      (activeProvider === profile.provider ? profile.model : '');
    updateKeys();
    renderCatalog();
  }
  for (const button of providerButtons) button.onclick = () => {
    if (offline || button.dataset.provider === provider()) return;
    el('provider').value = button.dataset.provider;
    switchModel();
    status('');
  };
  el('filter').oninput = filterCatalog;
  el('flash').onclick = () => {
    if (offline || provider() !== 'deepseek') return;
    el('model').value = 'deepseek-flash';
    markModel();
    status('Выбран DeepSeek Flash. Сохраните профиль, чтобы применить модель.');
  };
  el('model').oninput = () => { markModel(); status(''); };
  let listening = false, micError = '', level = 0, speaking = false, stateText = '';
  let defaultDevice = '', activeDevice = '', availableDevices = [], micRaf = null;
  let inputSelection = !native, inputsLoaded = false, micRevision = 0;
  function micStateKind() {
    if (micError) return 'error';
    if (!listening) return 'off';
    if (stateText === 'Распознаю речь…') return 'recognizing';
    if (stateText === 'Не удалось распознать речь') return 'error';
    if (speaking) return 'speaking';
    return 'listening';
  }
  function updateDeviceNote() {
    const selected = el('microphone').value;
    const saved = profile.microphone || '';
    const activeName = (listening && activeDevice) || saved || defaultDevice || 'Устройство по умолчанию';
    if (!inputsLoaded) {
      el('mic-device').textContent = micError || 'Проверяю микрофоны Windows…';
      return;
    }
    if (!inputSelection) {
      el('mic-device').textContent = 'Эта версия ядра использует вход Windows по умолчанию. Для выбора микрофона обновите Астру.';
      return;
    }
    if (selected !== saved) {
      const targetName = selected || (defaultDevice ? `По умолчанию (${defaultDevice})` : 'Устройство по умолчанию');
      el('mic-device').textContent = `Выбрано: ${targetName} (не сохранено · сейчас: ${activeName})`;
      return;
    }
    if (saved && !availableDevices.includes(saved)) {
      el('mic-device').textContent = `Устройство «${saved}» сейчас не подключено. Выберите другое или обновите список.`;
      return;
    }
    el('mic-device').textContent = !saved && !defaultDevice && !availableDevices.length
      ? 'Нет доступных микрофонов. Подключите устройство и обновите список.'
      : (listening ? 'Активный вход WASAPI · ' : 'Вход WASAPI · ') + activeName;
  }
  function renderMicStatus() {
    micRaf = null;
    const clamped = listening ? Math.max(0, Math.min(1, level)) : 0;
    const pct = Math.round(clamped * 100);
    const kind = micStateKind();
    const wakeHint = el('wake_only').checked ? `Жду обращения «${el('wake_name').value.trim() || 'Астра'}»` : 'Слушаю';
    const info = micError || (!listening ? 'Микрофон выключен' :
      stateText === 'Распознаю речь…' || stateText === 'Не удалось распознать речь' ? stateText :
      speaking ? 'Слышу вас' : stateText || wakeHint);
    const infoEl = el('mic-info');
    if (infoEl.textContent !== info) infoEl.textContent = info;
    infoEl.dataset.state = kind;
    infoEl.dataset.error = kind === 'error' ? 'yes' : 'no';
    const label = listening ? 'Выключить микрофон' : 'Включить микрофон';
    if (el('listen').textContent !== label) el('listen').textContent = label;
    const pctText = `${pct}%`;
    if (el('level-pct').textContent !== pctText) el('level-pct').textContent = pctText;
    const meter = el('signal-meter');
    if (meter.getAttribute('aria-valuenow') !== String(pct)) meter.setAttribute('aria-valuenow', String(pct));
    const bar = el('level');
    bar.style.transform = 'scaleX(' + clamped + ')';
    bar.dataset.speaking = speaking && listening ? 'yes' : 'no';
    bar.dataset.state = kind;
    updateDeviceNote();
  }
  function micStatus(immediate = false) {
    if (immediate) {
      if (micRaf !== null) { cancelAnimationFrame(micRaf); micRaf = null; }
      renderMicStatus();
      return;
    }
    if (micRaf === null) micRaf = requestAnimationFrame(renderMicStatus);
  }
  function showExample() {
    const name = el('wake_name').value.trim() || 'Астра';
    el('example').textContent = el('wake_only').checked ?
      'Начните с имени. Например, «' + name + ', открой браузер» или «' + name + ', найди информацию о Байкале».' :
      'Можно говорить сразу, например «Сделай скрин» или «Что на экране?». Для запуска назовите имя, например «' + name + ', открой браузер».';
    micStatus();
  }
  el('wake_name').oninput = el('wake_only').onchange = showExample;
  el('microphone').onchange = () => {
    updateDeviceNote();
    if (el('microphone').value !== profile.microphone) {
      status(listening ? 'Нажмите «Сохранить профиль», чтобы переключить микрофон.' :
        'Микрофон выбран. Нажмите «Сохранить профиль» или «Включить микрофон».');
    }
  };
  window.addEventListener('astra-mic', ({detail:m}) => {
    if (!m || typeof m !== 'object') return;
    if (typeof m.running === 'boolean') {
      micRevision++;
      listening = m.running;
      if (!listening) { level = 0; speaking = false; activeDevice = ''; }
      micError = m.error || '';
      stateText = typeof m.message === 'string' ? m.message : '';
      micStatus(true);
      return;
    }
    if (m.type === 'mic.level' && Number.isFinite(m.level)) {
      if (!listening) return;
      level = Math.max(0, Math.min(1, m.level));
      speaking = m.speech === true;
      micError = '';
      micStatus();
    }
  });
  async function refreshDevices(selected, forceRefresh = false) {
    let devices = [];
    const revision = micRevision;
    if (api.get_audio_input_state) {
      const info = await api.get_audio_input_state(forceRefresh);
      devices = Array.isArray(info?.devices) ? info.devices : [];
      defaultDevice = typeof info?.default === 'string' ? info.default : '';
      inputSelection = !native || info?.available === true;
      if (revision === micRevision) {
        if (typeof info?.running === 'boolean') listening = info.running;
        activeDevice = listening && typeof info?.active === 'string' ? info.active : '';
        micError = info?.error || '';
      }
    } else {
      devices = await api.get_microphones();
      defaultDevice = '';
    }
    availableDevices = devices;
    inputsLoaded = true;
    const select = el('microphone');
    if (forceRefresh) selected = select.value;
    const defaultLabel = defaultDevice ? `Устройство по умолчанию (${defaultDevice})` : 'Устройство по умолчанию';
    select.replaceChildren(new Option(defaultLabel, ''));
    if (selected && !devices.includes(selected)) {
      select.add(new Option(selected + (inputSelection ? ' · недоступен' : ' · сохранён в профиле'), selected));
    }
    for (const id of devices) select.add(new Option(id, id));
    select.value = selected;
    select.disabled = !inputSelection;
    micStatus(true);
    return devices.length;
  }
  // Audio enumeration must not block the model picker or reset a saved input.
  if (profile.microphone) el('microphone').add(new Option(profile.microphone, profile.microphone));
  el('listen').disabled = el('microphone').disabled = el('devices').disabled = true;
  async function initDevices() {
    try { await refreshDevices(profile.microphone); }
    catch { micError = 'Не удалось получить список микрофонов Windows.'; }
    if (api.get_offline_stt_state) {
      const revision = micRevision;
      const mic = await api.get_offline_stt_state().catch(()=>({}));
      if (revision === micRevision) {
        if (typeof mic.running === 'boolean') listening = mic.running;
        micError = mic.error || micError;
      }
    }
    el('microphone').disabled = !inputsLoaded || !inputSelection;
    el('devices').disabled = inputsLoaded && !inputSelection;
    el('listen').disabled = !api.toggle_offline_stt;
    micStatus(true);
  }
  el('listen').onclick = async () => {
    const chosen = el('microphone').value;
    if (!listening && chosen !== profile.microphone) {
      if (!api.save_profile) {
        status('Сначала сохраните выбор микрофона.', true);
        return;
      }
      el('listen').disabled = true;
      status('Применяю выбранный микрофон…');
      try {
        const next = { ...profile, microphone: chosen };
        check(await api.save_profile(next));
        profile.microphone = chosen;
        send('profile', profile);
        updateDeviceNote();
        status('Микрофон сохранён');
      } catch (e) {
        status(e instanceof Error ? e.message : 'Не удалось переключить микрофон', true);
        el('listen').disabled = false;
        return;
      } finally {
        el('listen').disabled = !api.toggle_offline_stt;
      }
    }
    document.getElementById('pill-stt-toggle')?.click();
  };
  bind('devices', async () => {
    const count = await refreshDevices(el('microphone').value, true);
    status(count ? 'Устройств ввода WASAPI · ' + count : 'Дополнительные микрофоны не найдены.');
  });
  micStatus(true);
  for (const [k,v] of Object.entries(profile)) {
    const field = el(k);
    if (!field) continue;
    field[typeof v === 'boolean' ? 'checked':'value'] = v;
  }
  showExample();
  void initDevices();
  el('provider').disabled = Boolean(offline);
  el('offline').hidden = !offline;
  if (offline) for (const id of ['provider','web','auto_city','brave','add-brave','weather']) el(id).disabled=true;
  el('volume').oninput = () => { el('gain').value = el('volume').value+'%'; };
  el('volume').oninput();
  el('pause_ms').oninput = () => {
    const seconds = (Number(el('pause_ms').value) / 1000).toFixed(1).replace('.', ',');
    el('pause-value').value = seconds + ' с';
    el('pause_ms').setAttribute('aria-valuetext', seconds + ' с');
  };
  el('pause_ms').oninput();
  switchModel();
  send('profile',profile);
  for (const brave of [true,false]) for (const remove of [true,false]){
    bind((remove?'clear':'add')+(brave?'-brave':''), async ()=>{
      const service = brave ? 'brave' : provider();
      const field = el(brave?'brave':'secret');
      const key = field.value;
      if (!remove && !key.trim()) throw new Error('Введите API-ключ.');
      field.value = '';
      const res = check(await api.set_ai_key(service,key,remove));
      Object.assign(keys,res.keys);
      catalogs.delete(service);
      if(res.reset) {
        profile.provider = 'none';
        profile.model = '';
        if (provider() === service) {
          el('provider').value = 'none';
          switchModel();
        }
        send('profile',profile);
      }
      if (!brave && provider() === service) {
        ++catalogRequest;
        renderCatalog();
      }
      updateKeys();
      status(remove?'Ключ удалён':'Ключ сохранён в профиле Windows');
    });
  }
  el('refresh').onclick = async () => {
    const selected = provider();
    if (!keys[selected] || offline || selected === 'none') return;
    const request = ++catalogRequest;
    el('refresh').disabled = true;
    catalogNote('Загружаю модели…');
    try {
      const res = await api.list_models(selected);
      if (request !== catalogRequest) return;
      const models = check(res).models;
      if (!Array.isArray(models) || !models.length) throw new Error('Каталог пуст. Укажите ID вручную.');
      catalogs.set(selected, models);
      renderCatalog();
      (el('filter').hidden ? el('catalog').firstElementChild : el('filter'))?.focus();
    } catch (e) {
      if (request === catalogRequest) catalogNote(e.message || 'Каталог недоступен. Укажите ID вручную.', true);
    } finally {
      if (request === catalogRequest) el('refresh').disabled = false;
    }
  };
  bind('save',async ()=>{
    const next = {};
    for (const [k,v] of Object.entries(profile)) {
      const field = el(k);
      if (!field) { next[k] = v; continue; }
      next[k] = typeof v === 'boolean' ? field.checked : typeof v === 'number' ? Number(field.value) : k === 'microphone' ? field.value : field.value.trim();
    }
    if (!next.wake_name) next.wake_name = el('wake_name').value = 'Астра';
    if (!offline && next.provider !== 'none') {
      if (el('secret').value.trim() || !keys[next.provider]) throw new Error('Сначала сохраните API-ключ провайдера.');
      if (!next.model) throw new Error('Выберите модель из списка или введите ID вручную.');
    }
    const switched = next.microphone !== profile.microphone;
    check(await api.save_profile(next));
    Object.assign(profile,next);
    if (switched) activeDevice = '';
    updateDeviceNote();
    send('profile',profile);
    status('Профиль сохранён');
  });
  bind('weather',async ()=>{
    const w = check(await api.get_weather());
    send('weather',w);
    status(w.city+' · '+w.time+' · '+w.temperature+' °C · '+w.description);
  });
  for(const call of [false,true]) bind(call?'call':'check',async ()=>{
    const name = el('tool').value.trim();
    if (call && !name) throw new Error('Введите имя инструмента');
    const args = call ? JSON.parse(el('args').value) : {};
    if (!args || Array.isArray(args) || typeof args !== 'object') throw new Error('Ожидается объект JSON');
    el('result').textContent = '';
    const res = check(await api.mcp_request(call?name:'',args));
    el('result').textContent = res.result;
    status('Ответ MCP получен');
  });
}
