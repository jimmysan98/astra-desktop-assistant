// Review is ephemeral. Never derive an action from text or store tokens and frames.
const get = id => document.getElementById(id);
let wake = 'астра';
const prefix = /^(?:пк|управление пк|на компьютере|на пк)(?:[,: ]|$)/iu;
const visible = text => text.replace(/[\p{Cc}\p{Cf}]/gu, c =>
  '[U+' + c.codePointAt(0).toString(16).toUpperCase().padStart(4, '0') + ']');
export function isPCRequest(text) {
  const line = text.trim().toLowerCase().replaceAll('ё', 'е');
  if (prefix.test(line)) return true;
  const names = wake === 'астра' ? 'астра|джарвис|astra|jarvis' : wake;
  const address = new RegExp('^(?:' + names.replace(/[- ]+/g, '[-\\s]+') + ')[,.!?…:\\s—–-]+', 'u');
  return prefix.test(line.replace(address, ''));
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
  const allow = get('pc-allow');
  const note = get('pc-note');
  const picture = get('pc-picture');
  const image = picture.querySelector('img');
  const marker = picture.querySelector('span');
  let pending;
  let ready = false;
  let active;
  let openedAt = 0;
  let enterReview;

  function close() {
    pending = null;
    enterReview = null;
    ready = false;
    allow.disabled = true;
    dialog.close();
    select.replaceChildren();
    image.removeAttribute('src');
    picture.hidden = true;
    marker.hidden = true;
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
    const { token } = pending;
    close();
    try {
      if (await bridge().resolve_pc_review(token, index)) return;
    } catch { stop(); }
    toast('Подтверждение недоступно. Повторите запрос.');
  }

  function updateApproval() {
    const unread = body.scrollHeight - body.clientHeight - body.scrollTop > 2;
    allow.disabled = !ready || !select.value || unread;
    rule.textContent = unread ? 'Прокрутите до конца, чтобы проверить действие.' : ruleText;
  }

  function choose(event) {
    if (event?.isTrusted) openedAt = -Infinity;
    if (event) body.scrollTop = 0;
    const label = select.value ? select.selectedOptions[0].textContent : '';
    get('pc-target').textContent = label.length > 45 ? label : '';
    updateApproval();
  }
  body.onscroll = updateApproval;
  new ResizeObserver(updateApproval).observe(body);
  select.onchange = choose;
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
    const { id, token, windows, preview, cloud, description, point } = message;
    if (pending || !bridge()?.resolve_pc_review || !/^[a-f0-9]{32}$/.test(token) ||
        typeof description !== 'string' || (cloud && typeof cloud !== 'string') ||
        !Array.isArray(windows) || !windows.length || !windows.every(name => typeof name === 'string')) {
      stop();
      return;
    }
    pending = message;
    active = id;
    get('pc-title').textContent = cloud ? 'Разрешить анализ окна?' :
      preview ? 'Проверить действие ИИ' : 'Управление ПК';
    get('pc-description').textContent = visible(description);
    get('pc-cloud').hidden = !cloud;
    get('pc-cloud').textContent = visible(cloud || '');
    select.replaceChildren();
    if (windows.length > 1) select.add(new Option('Выберите окно…', ''));
    windows.forEach((name, i) => {
      const label = windows.length > 1 ? '№' + (i + 1) + ' · ' + visible(name) : visible(name);
      select.add(new Option(label, String(i)));
    });
    select.disabled = windows.length === 1;
    allow.textContent = cloud ? 'Разрешить для задачи' : 'Выполнить один раз';
    picture.hidden = true;
    ready = !preview;
    note.textContent = preview ? 'Загружаю снимок…' : cloud ?
      'Проверьте, что в окне нет личных данных. Подтверждение действует до конца задачи.' :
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
      if (point != null && (!Array.isArray(point) || point.length !== 2 ||
          !point.every(v => Number.isFinite(v) && v >= 0 && v <= 1))) {
        marker.hidden = true;
        note.textContent = 'Координаты вне снимка. Отмените действие и повторите запрос.';
        return;
      }
      marker.hidden = !point;
      if (point) {
        marker.style.left = point[0] * 100 + '%';
        marker.style.top = point[1] * 100 + '%';
      }
      openedAt = performance.now();
      note.textContent = point ? 'Кружком отмечена точка действия. Проверьте её перед подтверждением.' :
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
    start(id) { active = id; },
    finish(id) {
      if (active !== id) return;
      active = null;
      close();
    },
  };
}
