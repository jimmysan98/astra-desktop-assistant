// The avatar never sends model prompts or receives screen data. Its native
// bridge opens the regular composer and controls the existing microphone.
export function bindPCBar(controller) {
  const bar = document.getElementById('avatar-pc');
  const open = document.getElementById('avatar-pc-open');
  const text = open.querySelector('span');
  const mic = document.getElementById('avatar-pc-mic');
  const fold = document.getElementById('avatar-pc-hide');
  const wave = document.querySelector('#avatar-pc-wave path');
  const levels = new Float32Array(21);
  let listening = false, active = false, collapsed = false, narrow = false, revision = 0;
  let pressedStop = false, stopUntil = 0, taskEndedWithMic = false;
  let lastX = -1, lastY = -1, lastWidth = 0, held = false;
  const clamp = (value, lo, hi) => Math.max(lo, Math.min(hi, value));
  const labelText = () => narrow ? (active ? 'Работа' : 'ПК') :
    (active ? 'Астра управляет ПК' : 'Управление ПК');

  function position() {
    if (!controller.isReady || controller.container.hidden) return;
    bar.hidden = false;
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
    const width = bar.offsetWidth;
    const x = Math.round(clamp(cx - width / 2, 8, innerWidth - width - 8));
    const y = Math.round(clamp(top - bar.offsetHeight - 8, 9, innerHeight - bar.offsetHeight - 2));
    // Filter small idle head movements so that the controls stay easy to hit.
    if (width !== lastWidth || Math.abs(x - lastX) > 3 || Math.abs(y - lastY) > 3) {
      bar.style.transform = 'translate(' + x + 'px,' + y + 'px)';
      lastX = x; lastY = y; lastWidth = width;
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
      if (typeof state.active === 'boolean') active = state.active;
      // The Windows hook can end a task before pointerdown/keydown (including
      // as split {active:false} then {mic:false} updates). Guard just the first activation.
      if (prevActive && !active) {
        if (!listening) { stopUntil = performance.now() + 450; taskEndedWithMic = false; }
        else taskEndedWithMic = true;
      } else if (taskEndedWithMic && prevListening && !listening && !active) {
        stopUntil = performance.now() + 450;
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
  bar.oncontextmenu = event => event.stopPropagation();
  paint();
  return { position, update, sync, hide() { bar.hidden = true; hold(false); } };
}
