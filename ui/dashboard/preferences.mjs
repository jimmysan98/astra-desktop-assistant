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
    #pf-cloud:not([hidden]) {display:grid;gap:12px}
    #pf-mic-info {min-height:20px;font-weight:500}
    #pf-mic-info[data-state="speaking"] {color:#56c6a1}
    #pf-mic-info[data-state="recognizing"] {color:#e8b35c}
    #preferences .pref-row {row-gap:8px}
    #preferences .pref-row > button {min-height:35px}
    #preferences label:has(input[type=checkbox]) {display:grid;grid-template-columns:auto minmax(0,1fr);cursor:pointer}
    #preferences input[type=checkbox] {width:16px;height:16px;accent-color:var(--accent-cyan)}
    #preferences section {min-width:0;max-width:none}
    </style>
    <div class="pref-grid">
      <section class="settings-section-card control-card">
        <h2 class="settings-card-title">Общение</h2>
        <label>Как к вам обращаться<input id="pf-name" placeholder="Ваше имя" maxlength="60"></label>
        <label>Характер Астры<textarea id="pf-persona" placeholder="Отвечай кратко, с лёгкой иронией. Обращайся на ты." rows="3" maxlength="1000"></textarea></label>
        <label><input id="pf-memory" type="checkbox"> Использовать память для ответов</label>
        <p>История чатов хранится отдельно на этом устройстве. Удалить чат можно в его заголовке.</p>
        <label>Папка для команды «Найди файл…»<input id="pf-folder" placeholder="По умолчанию — папка пользователя"></label>
      </section>
      <section class="settings-section-card control-card" id="pf-speech">
        <h2 class="settings-card-title">Голосовое общение</h2>
        <label>Имя ассистента<input id="pf-wake_name" maxlength="40" placeholder="Астра" value="Астра"></label>
        <label><input id="pf-wake_only" type="checkbox"> Реагировать только на обращение по имени</label>
        <p id="pf-example"></p>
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
        <p>Выберите микрофон (например, Fifine или Steam Streaming) и сохраните профиль либо нажмите «Включить микрофон».</p>
        <label><span>Громкость Астры · <output id="pf-gain"></output></span><input type="range" min="0" max="100" id="pf-volume"></label>
      </section>
      <section class="settings-section-card control-card" id="pf-ai">
        <h2 class="settings-card-title">Модель чата</h2>
        <label>Провайдер<select id="pf-provider">
          <option value="none">Только команды · без ИИ</option><option value="deepseek">DeepSeek</option>
          <option value="openai">OpenAI · GPT</option><option value="xai">xAI · Grok</option>
          <option value="anthropic">Anthropic · Claude</option><option value="gemini">Google · Gemini</option>
          <option value="qwen">Qwen · Singapore</option><option value="openrouter">OpenRouter</option>
        </select></label>
        <p id="pf-local">Речь распознаётся на компьютере. Для свободного диалога выберите облачный ИИ и сохраните API-ключ.</p>
        <div id="pf-cloud" hidden>
          <p>После сохранения облачная модель получит сообщения, персонализацию и подходящие записи включённой памяти.</p>
          <label>API-ключ<input type="password" autocomplete="new-password" id="pf-secret"></label>
          <div class="pref-row"><button class="clay-btn" id="pf-add">Сохранить ключ</button><button class="clay-btn" id="pf-clear">Удалить</button></div>
          <label>ID модели<input list="pf-options" id="pf-model" placeholder="Введите ID или выберите из каталога"></label>
          <datalist id="pf-options"></datalist>
          <button class="clay-btn" id="pf-refresh">Загрузить каталог</button>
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
  const {keys, offline, native, ...profile} = check(await api.get_profile());
  const provider = () => el('provider').value;
  function updateKeys(){
    el('secret').placeholder = keys[provider()] ? 'Ключ сохранён' : 'Ключ провайдера';
    el('brave').placeholder = keys.brave ? 'Ключ сохранён' : 'Ключ для веб-поиска';
  }
  function switchModel(){
    const local = provider() === 'none';
    el('cloud').hidden = local || offline;
    el('local').hidden = !local && !offline;
    el('secret').value = '';
    el('model').value = provider() === profile.provider ? profile.model : '';
    el('options').replaceChildren();
    updateKeys();
  }
  let listening = false, micError = '', level = 0, speaking = false, stateText = '';
  let defaultDevice = '', availableDevices = [], micRaf = null;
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
    const activeName = saved || defaultDevice || 'Устройство по умолчанию';
    if (native) {
      el('mic-device').textContent = 'Активный движок: системный WASAPI (устройство по умолчанию).';
      return;
    }
    if (selected !== saved) {
      const targetName = selected || (defaultDevice ? `По умолчанию (${defaultDevice})` : 'Устройство по умолчанию');
      el('mic-device').textContent = `Выбрано: ${targetName} (не сохранено · сейчас: ${activeName})`;
      return;
    }
    if (saved && availableDevices.length && !availableDevices.includes(saved)) {
      el('mic-device').textContent = `Устройство «${saved}» сейчас не подключено. Выберите другое или обновите список.`;
      return;
    }
    el('mic-device').textContent = `Активный вход: ${activeName}`;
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
      'Начните фразу с имени. Например, «' + name + ', который час?». Распознавание идёт на компьютере.' :
      'Можно говорить сразу или обратиться по имени. Например, «' + name + ', который час?».';
    micStatus();
  }
  el('wake_name').oninput = el('wake_only').onchange = showExample;
  el('microphone').onchange = () => {
    updateDeviceNote();
    if (el('microphone').value !== profile.microphone) {
      status('Микрофон выбран — нажмите «Сохранить профиль» или «Включить микрофон».');
    }
  };
  window.addEventListener('astra-mic', ({detail:m}) => {
    if (!m || typeof m !== 'object') return;
    if (typeof m.running === 'boolean') {
      listening = m.running;
      if (!listening) { level = 0; speaking = false; }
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
    if (api.get_audio_input_state) {
      const info = await api.get_audio_input_state(forceRefresh);
      devices = Array.isArray(info?.devices) ? info.devices : [];
      defaultDevice = typeof info?.default === 'string' ? info.default : '';
      if (typeof info?.running === 'boolean') listening = info.running;
      if (info?.error && !listening) micError = info.error;
    } else {
      devices = await api.get_microphones();
      defaultDevice = '';
    }
    availableDevices = devices;
    const select = el('microphone');
    const defaultLabel = defaultDevice ? `Устройство по умолчанию (${defaultDevice})` : 'Устройство по умолчанию';
    select.replaceChildren(new Option(defaultLabel, ''));
    if (selected && !devices.includes(selected)) select.add(new Option(selected + ' · недоступен', selected));
    for (const id of devices) select.add(new Option(id, id));
    select.value = selected;
    updateDeviceNote();
    return devices.length;
  }
  try { await refreshDevices(profile.microphone); }
  catch { status('Не удалось получить список устройств. Проверьте доступ к микрофону в Windows.', true); }
  if (api.get_offline_stt_state) {
    const mic = await api.get_offline_stt_state().catch(()=>({}));
    listening = Boolean(mic.running);
    micError = mic.error || '';
  }
  el('listen').disabled = !api.toggle_offline_stt;
  el('listen').onclick = async () => {
    const chosen = el('microphone').value;
    if (chosen !== profile.microphone) {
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
  el('microphone').disabled = native;
  el('devices').disabled = native;
  el('provider').onchange = switchModel;
  el('offline').hidden = !offline;
  if (offline) for (const id of ['provider','web','auto_city','brave','add-brave','weather']) el(id).disabled=true;
  el('volume').oninput = () => { el('gain').value = el('volume').value+'%'; };
  el('volume').oninput();
  switchModel();
  window.addEventListener('astra-thread', () => { api.new_conversation?.()?.catch?.(() => {}); });
  send('profile',profile);
  for (const brave of [true,false]) for (const remove of [true,false]){
    bind((remove?'clear':'add')+(brave?'-brave':''), async ()=>{
      const field = el(brave?'brave':'secret');
      const key = field.value;
      field.value = '';
      const res = check(await api.set_ai_key(brave?'brave':provider(),key,remove));
      Object.assign(keys,res.keys);
      if(res.reset) {
        profile.provider = 'none';
        profile.model = '';
        el('provider').value = 'none';
        switchModel();
        send('profile',profile);
      }
      updateKeys();
      status(remove?'Ключ удалён':'Ключ сохранён в профиле Windows');
    });
  }
  bind('refresh',async ()=>{
    const selected = provider();
    const res = check(await api.list_models(selected));
    if (provider() !== selected) return status('');
    el('options').replaceChildren(...res.models.map(id=>new Option(id,id)));
    status('Моделей в каталоге · '+res.models.length);
    el('model').focus();
  });
  bind('save',async ()=>{
    const next = {};
    for (const [k,v] of Object.entries(profile)) {
      const field = el(k);
      if (!field) { next[k] = v; continue; }
      next[k] = typeof v === 'boolean' ? field.checked : typeof v === 'number' ? Number(field.value) : k === 'microphone' ? field.value : field.value.trim();
    }
    if (!next.wake_name) next.wake_name = el('wake_name').value = 'Астра';
    check(await api.save_profile(next));
    Object.assign(profile,next);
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
