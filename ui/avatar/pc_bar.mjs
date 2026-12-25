// The avatar never sends model prompts or receives screen data. Its native
// bridge opens the regular composer and controls the existing microphone.
export function bindPCBar(controller) {
  const bar = document.getElementById('avatar-pc');
  const restore = document.getElementById('restore-commands');
  const controls = document.getElementById('embedded-controls').content;
  const open = controls.getElementById('avatar-pc-open');
  const text = open.querySelector('span');
  const mic = controls.getElementById('avatar-pc-mic');
  const fold = controls.getElementById('avatar-pc-hide');
  const wave = controls.querySelector('#avatar-pc-wave path');
  const subtitle = document.getElementById('avatar-caption');
  const phrase = subtitle.querySelector('span');
  let speakingEpoch = -1n, ended = false, captionTimer, scrollText;
  let captionHeight = 0, captionWidth = 0, captionX = -1, captionY = -1;
  const levels = new Float32Array(21);
  let listening = false, active = false, collapsed = false, narrow = false, revision = 0;
  let completed = null;
  let pressedStop = false, stopUntil = 0, taskEndedWithMic = false;
  // Native pointer delivery can lag behind a Stop notification under load.
  // Consume only one stale activation. A second press remains intentional.
  const stopGrace = 1500;
  let lastX = -1, lastY = -1, lastWidth = 0, held = false;
  let dockX = null, dockY = null, dockWidth = 0, dockHeight = 0;
  const native = () => controller.commandBar ?? Boolean(controller.api?.position_pc_bar);
  const barHeight = () => native() ? (controller.barVisible === false ? 38 : controller.barHeight || 94) : bar.offsetHeight;
  const clamp = (value, lo, hi) => Math.max(lo, Math.min(hi, value));
  function labelText() {
    if (active && completed !== null) {
      return narrow ? 'Авто ' + completed : 'Шагов ' + completed + ' · Esc — стоп';
    }
    return narrow ? (active ? 'Работа' : 'ПК') : (active ? 'Астра управляет ПК' : 'Управление ПК');
  }

  function clearCaption() {
    clearTimeout(captionTimer);
    scrollText?.cancel();
    subtitle.hidden = true;
    phrase.textContent = '';
    captionHeight = 0;
    controller.container.style.removeProperty('--speech-fit');
    position();
  }

  function fitCaption() {
    if (subtitle.hidden) return;
    const clip = phrase.parentElement;
    // Keep whole lines on short viewports. Only unusually long phrases scroll.
    const lines = clamp(Math.floor((innerHeight - 90) / 18), 1, 4);
    clip.style.maxHeight = (lines * 18) + 'px';
    captionHeight = subtitle.offsetHeight;
    captionWidth = subtitle.offsetWidth;
    // At the top of the monitor there may be no extra transparent margin.
    // In that case keep the feet anchored and make room just while speaking.
    const stage = controller.container;
    const needed = 9 + barHeight() + 6 + captionHeight + 6;
    const fit = clamp(1 - (needed - stage.offsetTop) / Math.max(1, stage.offsetHeight), .45, 1);
    stage.style.setProperty('--speech-fit', String(fit));
    scrollText?.cancel();
    const excess = phrase.offsetHeight - clip.clientHeight;
    if (excess > 0) {
      scrollText = phrase.animate([{ transform: 'translateY(0)' },
        { transform: 'translateY(-' + excess + 'px)' }], {
        delay: 800, duration: Math.max(1100, phrase.textContent.length * 48 - 1300), fill: 'forwards',
      });
    }
    position();
  }
  window.addEventListener('resize', fitCaption);
  new ResizeObserver(fitCaption).observe(controller.container);

  function caption(state) {
    if (typeof state?.text !== 'string' || typeof state.epoch !== 'string' ||
        !/^\d{1,20}$/.test(state.epoch)) return;
    const epoch = BigInt(state.epoch);
    if (epoch < speakingEpoch || (epoch === speakingEpoch && ended)) return;
    speakingEpoch = epoch;
    ended = !state.text || state.interrupted;
    if (ended) {
      clearTimeout(captionTimer);
      if (state.interrupted) clearCaption();
      else captionTimer = setTimeout(clearCaption, 550);
      return;
    }
    if (controller.container.hidden || document.hidden) return;
    clearTimeout(captionTimer);
    phrase.textContent = state.text;
    subtitle.hidden = false;
    fitCaption();
    // Also recover if the completion signal is lost during playback.
    captionTimer = setTimeout(clearCaption, 30000);
  }

  function position() {
    if (!controller.isReady || controller.container.hidden) return;
    const docked = native();
    // A compact shell must never mount two sets of controls, even for a
    // frame while the avatar is reconnecting to its notification stream.
    const embedded = !docked && Boolean(controller.api?.open_avatar_pc || controller.api?.get_avatar_pc_state);
    if (embedded && !bar.hasChildNodes()) bar.append(controls);
    bar.hidden = !embedded;
    restore.hidden = !docked || controller.barVisible !== false;
    const nextNarrow = innerWidth < 226;
    if (nextNarrow !== narrow) {
      narrow = nextNarrow;
      bar.dataset.narrow = String(narrow);
      text.textContent = labelText();
    }
    // The surface includes the native viewport, seat lift and the scale of a
    // docked pose. headBounds is normalized in that same moving surface.
    const rect = controller.canvas.parentElement.getBoundingClientRect();
    const head = controller.viewer?.headBounds;
    const valid = head && [head.x, head.y, head.ry].every(Number.isFinite);
    const cx = rect.left + (valid ? clamp(head.x, .08, .92) : .5) * rect.width;
    const top = rect.top + (valid ? clamp(head.y - head.ry * 1.28, 0, .46) : 0) * rect.height;
    const width = docked ? 38 : bar.offsetWidth;
    const height = barHeight();
    const x = Math.round(clamp(cx - width / 2, 8, innerWidth - width - 8));
    const below = captionHeight ? captionHeight + 6 : 0;
    const y = Math.round(clamp(top - height - 8 - below, 9, innerHeight - height - below - 2));
    if (docked && controller.api?.position_pc_bar && innerWidth && innerHeight) {
      // The panel has its own keyboard focus. Only send the head anchor when
      // the pose or host geometry changes, not on each frame of a walk.
      const centre = Math.round(clamp(cx, 0, innerWidth));
      const bottom = clamp(y + height, 0, innerHeight);
      if (innerWidth !== dockWidth || innerHeight !== dockHeight ||
          Math.abs(centre - dockX) > 6 || Math.abs(bottom - dockY) > 6) {
        dockWidth = innerWidth; dockHeight = innerHeight;
        dockX = centre; dockY = bottom;
        Promise.resolve(controller.api.position_pc_bar(centre / innerWidth, bottom / innerHeight))
          .catch(() => { dockWidth = 0; });
      }
    }
    // Filter small idle head movements so that the controls stay easy to hit.
    if (width !== lastWidth || Math.abs(x - lastX) > 3 || Math.abs(y - lastY) > 3) {
      (docked ? restore : bar).style.transform = 'translate(' + x + 'px,' + y + 'px)';
      lastX = x; lastY = y; lastWidth = width;
    }
    if (captionHeight) {
      const left = Math.round(clamp(lastX + (width - captionWidth) / 2, 8, innerWidth - captionWidth - 8));
      const above = lastY + height + 6;
      if (captionX !== left || captionY !== above) {
        subtitle.style.transform = 'translate(' + left + 'px,' + above + 'px)';
        captionX = left;
        captionY = above;
      }
    }
  }

  function drawLevel(value) {
    levels.copyWithin(0, 1);
    levels[levels.length - 1] = Math.sqrt(clamp(value, 0, 1));
    let d = '';
    // The newest level is the centre peak. It must be visible on the first tick.
    const centre = levels.length - 1;
    for (let i = 0; i <= centre * 2; i++) {
      const sample = centre - Math.abs(i - centre);
      const height = .3 + 10 * levels[sample] * (sample / centre) ** 1.35;
      d += 'M' + (2 + i * 3) + ' ' + (12 - height).toFixed(1) + 'v' + (height * 2).toFixed(1);
    }
    wave.setAttribute('d', d);
  }

  function paint() {
    const small = collapsed && !active && !listening;
    bar.classList.toggle('compact', small);
    bar.dataset.mode = active ? 'working' : listening ? 'listening' : 'idle';
    bar.dataset.mic = String(listening);
    narrow = innerWidth < 226;
    bar.dataset.narrow = String(narrow);
    text.textContent = labelText();
    const label = small ? 'Развернуть управление ПК' : active ? 'Открыть текущую задачу' :
      listening ? 'Микрофон включён. Открыть чат' : 'Открыть управление ПК в чате';
    open.title = label;
    open.setAttribute('aria-label', label);
    mic.title = active ? (listening ? 'Остановить задачу и выключить микрофон' : 'Остановить задачу') :
      listening ? 'Выключить микрофон' : 'Включить микрофон';
    mic.setAttribute('aria-label', mic.title);
    position();
  }

  function update(state) {
    if (!state) return;
    if (typeof state.mic === 'boolean' || typeof state.active === 'boolean') {
      ++revision;
      const prevActive = active;
      const prevListening = listening;
      if (typeof state.mic === 'boolean' && listening !== state.mic) {
        listening = state.mic;
        levels.fill(0);
        drawLevel(0);
      }
      if (typeof state.active === 'boolean') {
        active = state.active;
        completed = active && Number.isSafeInteger(state.completed) && state.completed >= 0 &&
          state.completed <= 999 ? state.completed : null;
      }
      // The Windows hook can end a task before pointerdown/keydown (including
      // as split {active:false} then {mic:false} updates). Guard just the first activation.
      if (prevActive && !active) {
        if (!listening) { stopUntil = performance.now() + stopGrace; taskEndedWithMic = false; }
        else taskEndedWithMic = true;
      } else if (taskEndedWithMic && prevListening && !listening && !active) {
        stopUntil = performance.now() + stopGrace;
        taskEndedWithMic = false;
      } else if (active) {
        taskEndedWithMic = false;
        stopUntil = 0;
      }
      paint();
    }
    if (listening && Number.isFinite(state.level)) drawLevel(state.level);
  }

  async function sync() {
    const ticket = ++revision;
    try {
      const state = await controller.api?.get_avatar_pc_state?.();
      if (ticket === revision) update(state);
    } catch { /* a reconnect will supply the current state */ }
  }

  function fail(message) {
    controller.interactions?.react(message, 'sad');
  }

  open.onclick = async () => {
    if (bar.classList.contains('compact')) {
      collapsed = false;
      return paint();
    }
    try {
      if (active || listening) return await controller.api.on_avatar_click();
      if (!await controller.api.open_avatar_pc()) fail('Чат недоступен');
    } catch { fail('Чат недоступен'); }
  };
  restore.onclick = async () => {
    try {
      if (!await controller.api.open_avatar_pc()) fail('Панель недоступна');
    } catch { fail('Панель недоступна'); }
  };
  fold.onclick = () => {
    collapsed = true;
    paint();
    open.focus({ preventScroll: true });
  };
  mic.onpointerdown = () => { pressedStop = active || listening || performance.now() < stopUntil; };
  mic.onkeydown = event => {
    if (event.key !== ' ' && event.key !== 'Enter') return;
    if (event.repeat) return event.preventDefault();
    pressedStop = active || listening || performance.now() < stopUntil;
  };
  mic.onclick = async event => {
    if (!event.isTrusted || mic.disabled) return;
    const stopping = active || listening;
    const staleStop = pressedStop && !stopping;
    pressedStop = false;
    stopUntil = 0;
    if (staleStop) return;
    const api = controller.api;
    mic.disabled = true;
    try {
      if (!stopping) {
        if (!await api.toggle_offline_stt(true)) throw new Error();
        update({ mic: true });
      } else {
        // Issue both stop requests independently, including when one bridge
        // method rejects or is still waiting for Windows to finish.
        const results = await Promise.allSettled([
          active && Promise.resolve().then(() => api.stop_pc_control()),
          listening && Promise.resolve().then(async () => {
            if (!await api.toggle_offline_stt(false)) throw new Error();
            update({ mic: false });
          }),
        ]);
        if (results.some(result => result.status === 'rejected')) throw new Error();
      }
    } catch { fail('Проверьте микрофон и подключение Астры'); }
    finally {
      mic.disabled = false;
      await sync();
    }
  };

  function hold(value) {
    if (held === value) return;
    held = value;
    if (!document.getElementById('avatar-menu').hidden) return;
    Promise.resolve(controller.api?.hold_avatar?.(value)).catch(() => {});
  }
  bar.onpointerenter = () => hold(true);
  bar.onpointerleave = () => hold(false);
  restore.onpointerenter = () => hold(true);
  restore.onpointerleave = () => hold(false);
  bar.oncontextmenu = event => event.stopPropagation();
  paint();
  return { position, update, sync, caption, clearCaption, fitCaption,
    hide() { clearCaption(); bar.hidden = restore.hidden = true; hold(false); } };
}
