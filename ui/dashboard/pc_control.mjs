// Review is ephemeral. Never derive an action from text or store tokens and frames.
const get = id => document.getElementById(id);
let wake = 'астра';
const prefix = /^(задач[аи] (?:на|для) пк|задача пк|пк|управление пк|на компьютере|на пк)([,: ]+|$)/iu;
const spoken = /^(?:окна|список окон|покажи|какие окна|открой|запусти|переключись|активируй|снимок|сделай|скрин|скриншот|клик|кликни|щелкни|двойной|правый|нажми|перемести|наведи|перетащи|прокрути|пролистай|напечатай|набери|введи|добавь|допиши|впиши|замени|убери|сотри|очисти|исправь|отредактируй|поменяй|закрой|вычисли|посчитай|в окне|помощь|команды|стоп|останови|отмена|найди|выбери|посмотри|прочитай|опиши|задача|автозадача)(?![\p{L}\p{N}_])/u;
// Mark a typed command as local before the first history write. Only the
// backend parses actions and binds them to the approved window.
const directInput = /^(?:клик(?:ни)?|(?:дважды )?щелкни|двойной клик|правый клик|нажми|перетащи|(?:перемести|передвинь|подвинь|наведи) (?:мышь|мышку|курсор|указатель)|прокрути|пролистай|напечатай|набери текст|введи|выдели все|скопируй выделенное|открой новую вкладку|перейди в адресную строку|переключись на|активируй окно|покажи (?:список )?окна|список окон|какие окна открыты|(?:сделай )?снимок окна|опиши окно|что (?:ты )?(?:видишь|видно) в окне)(?![\p{L}\p{N}_])/u;
const windowTask = /^(?:найди|выбери|посмотри|прочитай|опиши|выдели|открой|набери|напиши|задача|перенеси|перепиши|скопируй)(?![\p{L}\p{N}_])/u;
const look = /^(?:(?:посмотри|взгляни)(?:[, ]+(?:пожалуйста|сюда|на (?:это|окно|выделенны[йе] (?:текст|слова))|что (?:я выделила?|выделено|видно|ты видишь)))?|(?:прочитай|переведи|покажи) выделенн(?:ое|ый текст|ые слова)(?: на [а-я-]+(?: язык)?)?|что (?:я выделила?|выделено)(?: в окне)?)\s*[.!?…]*$/u;
const messageCommand = /^(?:(?:напиши(?: и отправь)?|отправь|пошли|измени|отредактируй|исправь|удали|очисти|замени) (?:(?:мое )?(?:(?:не ?отправленное|отправленное) )?сообщение|черновик|в (?:открытый )?чат)|создай черновик)(?![\p{L}\p{N}_])/u;
const lookSpeech = /^(?:(?:посмотри|посмотрю|глянь|взгляни|прочитай|скажи|переведи|объясни) (?:и переведи )?)?(?:(?:мне |пожалуйста )?(?:то )?что (?:здесь |тут |там |сейчас )?(?:написано|я (?:тут |там |сейчас )?выделила?|выделено)|(?:этот )?выделенный (?:мной )?текст|выделенное|текст который я выделила?)(?: я (?:это |его |этот текст )?выделила?)?(?: и переведи(?: его| это)?)?(?: на [а-я-]+(?: язык)?)?$/u;
export function isWindowLook(line) {
  line = line.trim().toLowerCase().replaceAll('ё', 'е').replace(/^пожалуйста[,\s]+/u, '');
  const speech = line.replace(/[\s,.!?…:—–]+/gu, ' ').trim();
  return look.test(line) || (lookSpeech.test(speech) &&
    (/выдел(?:ил|ено|енный)/u.test(speech) || /^(?:посмотри|посмотрю|глянь|взгляни|прочитай|скажи|переведи|объясни) /u.test(speech)));
}
const specialInput = line => isWindowLook(line) || messageCommand.test(line) ||
  /^(?:(?:серия|по порядку)[,:]|(?:лкм|пкм|левый клик|нажмите)(?![\p{L}\p{N}_]))/u.test(line);
// Err on the side of keeping natural desktop commands out of persistent
// history. This predicate cannot launch or authorize a command.
const app = '(?:блокнот[ае]?|notepad|калькулятор[ае]?|calculator|paint|пейнт[ае]?|проводник[ае]?|браузер[ае]?|(?:microsoft )?edge|эдж[ае]?|(?:google )?chrome|хром[ае]?|firefox|фаерфокс[ае]?|steam|стим[ае]?|(?:microsoft )?(?:word|excel|powerpoint)|ворд[ае]?|эксел[ьяе]|пауэрпоинт[ае]?|telegram|телеграмм?[ае]?|discord|дискорд[ае]?|whatsapp|в[ао]тсап[ае]?|viber|вайбер[ае]?)';
const appLoc = '(?:блокноте|калькуляторе|дискорде|браузере|хроме|эдже|фаерфоксе|стиме)';
const appAdj = '(?:уже )?(?:открыт(?:ом|ое|ый|ую|ой)|активн(?:ом|ое|ый|ую|ой)|текущ(?:ем|ее|ий|ую|ей)|запущенн(?:ом|ое|ый|ую|ой)|нов(?:ом|ое|ый|ую|ой)|эт(?:ом|о|от|у|ой)|пуст(?:ом|ое|ой|ую))';
const appCtx = '(?:' + appAdj + ' ){0,2}(?:(?:окн[еоа]|вкладк[еуи]) )?' + app;
const editVerb = '(?:добавь|допиши|впиши|припиши|замени|удали|убери|сотри|очисти|исправь|отредактируй|поменяй|напиши|напечатай|введи|набери)';
const inApp = new RegExp('^(?:в ' + appCtx + '|(?:напиши|напечатай|введи|набери)(?: текст)? в ' + app + '|(?:открой|запусти) ' + app + ')[,: ]+.', 'u');
const verbInApp = new RegExp('^' + editVerb + '(?: [^,\\r\\n:;!?«»"“”„]{1,40}?)? в ' + appCtx + '(?:$|[,: ]+.)', 'u');
const droppedInApp = new RegExp('^' + editVerb + ' ' + appLoc + '[,: ]+.', 'u');
const transfer = new RegExp('^(?:перенеси|скопируй|перепиши|вставь|перемести|сравни|прочитай|возьми) .*(?:из|в|во|на|между|и) (?:окн[аое] )?' + app + '(?![\\p{L}\\p{N}_])', 'u');
const guide = /^(?:покажи[, ]+(?:мне[, ]+)?где(?: находится)?|где(?: здесь| тут)?(?: находится)?|покажи|подсвети|укажи(?: на)?) (?:кнопк[ау]|надпись|пункт|поле|вкладк[ау]) /u;
const closeApp = new RegExp('^закрой ' + appCtx + '(?![\\p{L}\\p{N}_])', 'u');
const openSite = /^открой сайт \S+/u;
const openInBrowser = /^открой .+? в (?:браузере|хроме|эдже|фаерфоксе|текущей вкладке|этой вкладке|активной вкладке|новой вкладке)(?![\p{L}\p{N}_])/u;
const webVideoSearch = /^(?:найди|поищи|ищи) (?:на (?:youtube|ютубе|ютюбе)|в браузере)(?![\p{L}\p{N}_])/u;
const setMode = /^(?:включи|переключи на|перейди в) режим (?:сразу|с проверкой)\s*[.!]*$/u;
const activeWinCmd = /^(?:сохрани(?: (?:файл|документ))?|отмени(?: последнее)? действие|повтори действие|верни действие|скопируй (?:это|текст|выделенный текст)|вставь (?:сюда|текст|из буфера)|(?:сделай )?на весь экран|полноэкранный режим|выйди из полноэкранного режима|(?:разверни|сверни|восстанови)(?: (?:это|текущее))? окно|восстанови размер окна|закрой (?:текущее|это|активное) окно)\s*[.!]*$/u;
function localInput(text) {
  if (/^(?:стоп|остановись|останови управление)[.! ]*$/u.test(text)) return true;
  const line = text.replace(/^пожалуйста[,\s]+/u, '');
  const match = prefix.exec(line);
  if (match) {
    const query = line.slice(match[0].length).trim();
    return !query || Boolean(match[2].trim()) || spoken.test(query) || directInput.test(query)
      || inApp.test(query) || specialInput(query);
  }
  if (/^(?:введи меня в курс дела|в окне (?:дома|квартиры|комнаты|поезда))(?![\p{L}\p{N}_])/u.test(line)) return false;
  if (/^в окне [^,:]{1,200}[,: ]+не (?:найди|нажми|печатай|добавляй|меняй|заменяй|вводи|пиши) /u.test(line)) return false;
  if (/^автозадача(?:[,: ]|$)/u.test(line) || directInput.test(line) || specialInput(line)
      || inApp.test(line) || transfer.test(line) || guide.test(line)
      || (!line.endsWith('?') && (
        verbInApp.test(line) || droppedInApp.test(line) || closeApp.test(line)
        || openSite.test(line) || openInBrowser.test(line) || webVideoSearch.test(line)
        || setMode.test(line) || activeWinCmd.test(line)
      ))
      || /^(?:напиши|набери) (?:сюда|здесь|тут|в это поле|в этом поле)[,: ]+/u.test(line)) return true;
  if (!line.startsWith('в окне ')) return false;
  for (const sep of line.slice(7).matchAll(/[,:]\s*|\s+/gu)) {
    if (sep.index > 200) break;
    const punctuated = /^[,:]/u.test(sep[0]);
    let rest = line.slice(7 + sep.index + sep[0].length);
    if (punctuated) rest = rest.replace(/^пожалуйста[,\s]+/u, '');
    if (directInput.test(rest) || windowTask.test(rest) || specialInput(rest)) return true;
    if (punctuated) break;
  }
  return false;
}
const visible = text => text.replace(/[\p{Cc}\p{Cf}]/gu, c =>
  '[U+' + c.codePointAt(0).toString(16).toUpperCase().padStart(4, '0') + ']');
export function isPCRequest(text) {
  const line = text.trim().toLowerCase().replaceAll('ё', 'е');
  if (localInput(line)) return true;
  const names = wake === 'астра' ? 'астра|джарвис|astra|jarvis' : wake === 'астр' ? 'астр|астра' : wake;
  const address = new RegExp('^(?:' + names.replace(/[- ]+/g, '[-\\s]+') + ')(?:[,.!?…:\\s—–]|-(?=\\s|$))[,.!?…:\\s—–-]*', 'u');
  return localInput(line.replace(address, ''));
}

export function messageCommandText(operation, chat, original, text) {
  const quote = raw => {
    const value = raw.trim();
    if (!value || value.length > 1000 || /[\p{Cc}\p{Cf}]/u.test(value))
      throw new Error('Укажите одну строку без скрытых символов, до 1000 знаков.');
    for (const [open, close] of ['«»', '“”', '„“', '""']) {
      if (!value.includes(close)) return open + value + close;
    }
    throw new Error('Упростите кавычки в сообщении.');
  };
  const name = chat.trim() ? ' ' + quote(chat) : '';
  const dest = name ? ' в чат' + name : '';
  const source = name ? ' в чате' + name : '';
  const actions = {
    write: () => 'Напиши сообщение' + dest + ': ' + quote(text),
    send: () => 'Отправь сообщение' + dest + ': ' + quote(text),
    replace: () => 'Измени черновик' + source + ' на ' + quote(text),
    send_draft: () => 'Отправь черновик' + dest,
    clear: () => 'Очисти черновик' + source,
    edit: () => 'Измени отправленное сообщение' + source + ' ' + quote(original) + ' на ' + quote(text),
    delete: () => 'Удали отправленное сообщение' + source + ' ' + quote(original),
  };
  if (!Object.hasOwn(actions, operation)) throw new Error('Выберите действие.');
  return 'ПК, ' + actions[operation]();
}

export function initMessenger({ getAnswer, prepare, canOpen }) {
  const dialog = get('message-draft');
  const form = get('message-form');
  const operation = get('message-operation');
  const chat = get('message-chat');
  const old = get('message-original');
  const text = get('message-text');
  const hint = get('message-hint');
  const use = get('message-use-answer');
  function render() {
    const value = operation.value;
    old.closest('label').hidden = !['edit', 'delete'].includes(value);
    text.closest('label').hidden = ['delete', 'send_draft', 'clear'].includes(value);
    old.required = !old.closest('label').hidden;
    text.required = !text.closest('label').hidden;
    use.hidden = !text.required || !getAnswer();
    hint.textContent = 'Команда появится в строке чата. Её ещё можно изменить или отменить.';
  }
  get('chat-messenger').onclick = () => {
    if (!canOpen()) return;
    const draft = get('chat-input-text').value;
    if (!isPCRequest(draft) && draft.length <= 1000) text.value = draft;
    render();
    dialog.showModal();
  };
  operation.onchange = render;
  use.onclick = () => {
    const reply = getAnswer().replace(/\s*[\r\n]+\s*/gu, ' ').trim();
    if (reply.length > 1000) {
      hint.textContent = 'Ответ длиннее 1000 знаков. Вставьте нужный фрагмент в поле текста.';
      return;
    }
    text.value = reply;
    text.focus();
  };
  get('message-cancel').onclick = () => dialog.close();
  dialog.onclose = () => form.reset();
  form.onsubmit = event => {
    event.preventDefault();
    try {
      const command = messageCommandText(operation.value, chat.value, old.value, text.value);
      if (!canOpen()) return;
      dialog.close();
      prepare(command);
    } catch (e) {
      hint.textContent = e.message;
    }
  };
}

export function initPC(bridge, toast) {
  window.addEventListener('astra-profile', ({ detail }) => {
    if (/^[\p{L} -]{1,40}$/u.test(detail.wake_name || ''))
      wake = detail.wake_name.toLowerCase().replaceAll('ё', 'е');
  });
  const dialog = get('pc-review');
  const body = dialog.querySelector('.pc-body');
  const rule = get('pc-rule');
  const ruleText = rule.textContent;
  const select = get('pc-window');
  const fixed = select.closest('.pc-choice');
  const remember = get('pc-remember');
  const rememberLabel = get('pc-remember-label');
  const inputChoice = get('pc-input-choice');
  const independent = get('pc-independent');
  const modes = get('pc-modes');
  const auto = get('pc-auto');
  const guided = get('pc-guided');
  const others = get('pc-others');
  const list = get('pc-window-list');
  const allow = get('pc-allow');
  const note = get('pc-note');
  const picture = get('pc-picture');
  const image = picture.querySelector('img');
  const marker = picture.querySelector('span');
  const destination = get('pc-destination');
  const path = picture.querySelector('line');
  const progress = get('pc-step');
  const zoom = get('pc-zoom');
  let pending;
  let ready = false;
  let active;
  let openedAt = 0;
  let enterReview;

  function setZoom(large) {
    picture.classList.toggle('zoomed', large);
    zoom.textContent = large ? 'Вписать' : 'Увеличить';
    zoom.setAttribute('aria-pressed', String(large));
    if (large) {
      const [x, y] = pending.point || [.5, .5];
      picture.scrollLeft = image.clientWidth * x - picture.clientWidth / 2;
      picture.scrollTop = image.clientHeight * y - picture.clientHeight / 2;
    }
  }
  zoom.onclick = () => {
    if (!pending || !ready) return;
    setZoom(!picture.classList.contains('zoomed'));
    updateApproval();
  };

  function close() {
    pending = null;
    enterReview = null;
    ready = false;
    allow.disabled = true;
    dialog.close();
    dialog.removeAttribute('data-preview');
    dialog.removeAttribute('data-task');
    auto.checked = guided.checked = false;
    inputChoice.hidden = true;
    independent.checked = false;
    modes.hidden = others.hidden = true;
    list.replaceChildren();
    get('pc-count').textContent = '';
    zoom.hidden = true;
    setZoom(false);
    select.replaceChildren();
    fixed.hidden = false;
    remember.checked = false;
    rememberLabel.hidden = true;
    image.removeAttribute('src');
    picture.hidden = true;
    marker.hidden = true;
    destination.hidden = true;
    progress.hidden = true;
    progress.textContent = '';
    for (const attr of ['x1', 'y1', 'x2', 'y2']) path.removeAttribute(attr);
    for (const id of ['pc-cloud', 'pc-target', 'pc-description', 'pc-note']) get(id).textContent = '';
  }

  function stop() {
    if (active) {
      Promise.resolve(bridge()?.stop_pc_control?.()).catch(() => {});
      active = null;
    }
    close();
  }

  async function decide(index) {
    if (!pending) return;
    const { token, id, voiceApproval } = pending;
    const persist = index === 0 && !rememberLabel.hidden && remember.checked;
    const input = !inputChoice.hidden && index !== null ? [independent.checked] : [];
    const indices = index !== null && !modes.hidden && auto.checked
      ? [index, ...Array.from(list.querySelectorAll('input:checked'), input => Number(input.value))] : null;
    close();
    try {
      if (persist ? await bridge().allow_pc_model(token) :
        indices ? await bridge().start_pc_task(token, indices, ...input) :
        await bridge().resolve_pc_review(token, index, ...input)) return;
      // The same grant can already have been consumed by speech. A concurrent
      // rejection still stops the action, as does a broken bridge.
      if (index !== null && voiceApproval === true &&
          await bridge().pc_review_pending?.(token) === false) return;
    } catch { /* Treat a disconnected bridge like a rejected grant. */ }
    if (active !== id || pending) return;
    stop();
    toast('Подтверждение недоступно. Повторите запрос.');
  }

  function updateApproval() {
    const unread = body.scrollHeight - body.clientHeight - body.scrollTop > 2;
    const blocked = independent.checked && pending?.requiresSystemInput === true;
    allow.disabled = !ready || !select.value || unread || blocked;
    rule.textContent = unread ? 'Прокрутите до конца, чтобы проверить действие.' :
      blocked ? 'Для этой команды нужен системный ввод. Снимите отметку или отмените запрос.' :
      independent.checked ? 'Фоновый ввод. Для остановки нажмите Esc или перейдите в выбранное окно.' :
      !modes.hidden ? 'Для остановки нажмите Esc, любую клавишу или двиньте мышь.' : ruleText;
  }

  function renderInput() {
    get('pc-input-hint').textContent = independent.checked
      ? pending?.requiresSystemInput === true ? 'Для этой команды фоновый ввод недоступен.' :
        'Можно работать в другом окне. Оставьте часть выбранного окна видимой. Если приложение отклонит ввод, Астра остановится.'
      : 'Астра переключится в выбранное окно и будет управлять системным курсором и клавиатурой.';
    updateApproval();
  }
  independent.onchange = renderInput;

  function countWindows() {
    const limit = pending.automation.maxWindows;
    const count = 1 + list.querySelectorAll('input:checked').length;
    get('pc-count').textContent = 'Выбрано ' + count + ' из ' + Math.min(limit, 1 + list.childElementCount);
    for (const input of list.querySelectorAll('input')) input.disabled = !input.checked && count >= limit;
    updateApproval();
  }

  function renderMode() {
    const automatic = !modes.hidden && auto.checked;
    get('pc-window-label').textContent = automatic ? 'С какого окна начать' : 'Окно приложения';
    others.hidden = true;
    list.replaceChildren();
    if (modes.hidden) return;
    const { windows, automation } = pending;
    get('pc-title').textContent = 'Задача на компьютере';
    allow.textContent = automatic ? 'Запустить автоматически' : 'Проверять шаги';
    note.textContent = automatic
      ? 'Астра управляет мышью и клавиатурой без подтверждения шагов. До ' + automation.steps +
        ' шагов или ' + Math.floor(automation.seconds / 60) + ' минут. Сервис также увидит названия выбранных окон. Исключите окна с личными данными.'
      : 'Астра работает в одном окне. Перед каждым действием вы увидите снимок и сможете отменить шаг.' +
        (Number.isSafeInteger(automation.guidedSteps) ? ' Лимит — ' + automation.guidedSteps + ' действий.' : '');
    if (!automatic || select.value === '') return;
    [...windows, ...automation.additional].forEach((name, index) => {
      if (index === Number(select.value)) return;
      const row = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.value = String(index);
      const label = document.createElement('span');
      label.textContent = visible(name);
      row.append(box, label);
      list.append(row);
    });
    list.scrollTop = 0;
    others.hidden = !list.childElementCount;
    countWindows();
  }

  function choose(event) {
    if (event?.isTrusted) openedAt = -Infinity;
    if (event) body.scrollTop = 0;
    renderMode();
    const label = select.value ? select.selectedOptions[0].textContent : '';
    get('pc-target').textContent = (fixed.hidden && rememberLabel.hidden) || label.length > 45 ? label : '';
    updateApproval();
  }
  body.onscroll = updateApproval;
  new ResizeObserver(updateApproval).observe(body);
  select.onchange = choose;
  modes.onchange = choose;
  list.onchange = countWindows;
  get('pc-deny').onclick = () => decide(null);
  dialog.oncancel = event => { event.preventDefault(); decide(null); };
  // Enter usually triggers a click on keydown. Wait for the key to be released
  // so that its keyup cannot interrupt the action or approve a second review.
  allow.onkeydown = event => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    if (event.isTrusted && !event.repeat && !allow.disabled) enterReview = pending;
  };
  allow.onblur = () => { enterReview = null; };
  allow.onkeyup = event => {
    if (event.key !== 'Enter') return;
    const matched = enterReview && enterReview === pending;
    enterReview = null;
    if (matched && event.isTrusted && !allow.disabled) decide(Number(select.value));
  };
  allow.onclick = event => {
    if (!event.isTrusted || allow.disabled || !pending) return;
    // A second click from the preceding window must not approve a newly opened prompt.
    if (event.detail > 1 || (event.detail && performance.now() - openedAt < 300)) {
      rule.textContent = 'Проверьте действие и нажмите ещё раз.';
      return;
    }
    decide(Number(select.value));
  };
  window.addEventListener('pagehide', stop);
  window.addEventListener('keydown', event => {
    if (active && !pending && event.key === 'Escape') get('btn-stop-chat').click();
  });

  async function review(message) {
    const { id, token, windows, preview, cloud, description, point, destination: end, step, limit } = message;
    if (pending || !bridge()?.resolve_pc_review || !/^[a-f0-9]{32}$/.test(token) ||
        typeof description !== 'string' || (cloud && typeof cloud !== 'string') ||
        !Array.isArray(windows) || !windows.length || !windows.every(name => typeof name === 'string')) {
      stop();
      return;
    }
    pending = message;
    active = id;
    fixed.hidden = message.fixedTarget === true && windows.length === 1;
    rememberLabel.hidden = !(fixed.hidden && message.rememberModel === true && cloud && bridge()?.allow_pc_model);
    remember.checked = false;
    inputChoice.hidden = message.inputChoice !== true;
    independent.checked = !inputChoice.hidden || message.independent === true;
    renderInput();
    const { automation } = message;
    const supportsAuto = Boolean(cloud && !preview && automation && bridge()?.start_pc_task &&
      Array.isArray(automation.additional) && automation.additional.every(name => typeof name === 'string') &&
      [automation.steps, automation.seconds, automation.maxWindows].every(n => Number.isSafeInteger(n) && n > 0));
    modes.hidden = !supportsAuto;
    auto.checked = supportsAuto;
    guided.checked = !supportsAuto;
    dialog.toggleAttribute('data-task', supportsAuto);
    const chatAction = typeof message.messageAction === 'string' ? visible(message.messageAction) : '';
    get('pc-title').textContent = chatAction ? (preview ? 'Проверьте чат и текст' : 'Мессенджер') :
      cloud ? (fixed.hidden ? 'Разрешить доступ модели?' : 'Разрешить анализ окна?') :
      preview ? (step === null ? 'Проверить действие по надписи' : 'Проверить действие ИИ') : 'Управление ПК';
    if (preview && Number.isInteger(step) && Number.isInteger(limit) && step > 0 && step <= limit) {
      progress.textContent = 'Шаг ' + step + ' из ' + limit;
      progress.hidden = false;
    }
    get('pc-description').textContent = visible(description);
    get('pc-cloud').hidden = !cloud;
    get('pc-cloud').textContent = visible(cloud || '');
    select.replaceChildren();
    if (windows.length > 1) select.add(new Option('Выберите окно…', ''));
    windows.forEach((name, i) => {
      const label = windows.length > 1 ? '№' + (i + 1) + ' · ' + visible(name) : visible(name);
      select.add(new Option(label, String(i)));
    });
    if (Number.isInteger(message.suggestedIndex) &&
        message.suggestedIndex >= 0 && message.suggestedIndex < windows.length) {
      select.value = String(message.suggestedIndex);
    }
    select.disabled = windows.length === 1;
    allow.textContent = chatAction || (cloud ? 'Разрешить для задачи' : 'Выполнить один раз');
    remember.onchange = () => {
      allow.textContent = remember.checked ? 'Разрешить и запомнить' : 'Разрешить для задачи';
      updateApproval();
    };
    picture.hidden = true;
    ready = !preview;
    dialog.toggleAttribute('data-preview', Boolean(preview));
    note.textContent = preview ? 'Загружаю снимок…' : chatAction ?
      'Окно и переписка остаются на компьютере. На этом этапе Астра только посмотрит окно.' : cloud ?
      (fixed.hidden ? 'Закройте личные данные. Без отметки разрешение действует только на эту задачу.' :
       'Проверьте, что в окне нет личных данных. Подтверждение действует до конца задачи.') :
      'Команда выполняется на компьютере. Координаты отсчитываются от верхнего левого угла видимой рабочей области окна.';
    dialog.showModal();
    openedAt = performance.now();
    body.scrollTop = 0;
    choose();
    if (!preview) return;
    try {
      const jpeg = await bridge().pc_preview(token);
      if (pending !== message) return;
      if (!jpeg) throw new Error();
      image.src = 'data:image/jpeg;base64,' + jpeg;
      await image.decode();
      if (pending !== message) return;
      picture.hidden = false;
      const validPoint = p => Array.isArray(p) && p.length === 2 &&
        p.every(v => Number.isFinite(v) && v >= 0 && v <= 1);
      if ((point != null && !validPoint(point)) || (end != null && (!point || !validPoint(end)))) {
        marker.hidden = true;
        note.textContent = 'Координаты вне снимка. Отмените действие и повторите запрос.';
        return;
      }
      marker.hidden = !point;
      if (point) {
        marker.style.left = point[0] * 100 + '%';
        marker.style.top = point[1] * 100 + '%';
      }
      destination.hidden = !end;
      if (end) {
        destination.style.left = end[0] * 100 + '%';
        destination.style.top = end[1] * 100 + '%';
        path.setAttribute('x1', point[0] * 100);
        path.setAttribute('y1', point[1] * 100);
        path.setAttribute('x2', end[0] * 100);
        path.setAttribute('y2', end[1] * 100);
      }
      openedAt = performance.now();
      zoom.hidden = image.naturalWidth <= image.clientWidth && image.naturalHeight <= image.clientHeight;
      note.textContent = chatAction ? 'Проверьте получателя и отметку. После запуска Астра выполнит одну операцию в этом чате.' :
        end ? 'Перетаскивание от круга до квадрата. Проверьте обе точки.' :
        point ? 'Кружком отмечена точка действия. Проверьте её перед подтверждением.' :
        'Проверьте окно и место ввода. При сомнении нажмите «Отмена».';
      ready = true;
      choose();
    } catch {
      if (pending === message) {
        note.textContent = 'Снимок недоступен. Отмените действие и повторите запрос.';
      }
    }
  }

  return {
    get active() { return active; },
    review, stop,
    dismiss(token) {
      if (pending && pending.token === token) close();
    },
    start(id) { active = id; },
    finish(id) {
      if (active !== id) return;
      active = null;
      close();
    },
  };
}
