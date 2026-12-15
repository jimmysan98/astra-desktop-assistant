import { AvatarCues, SEAT_RATIO } from '../avatar/avatar_motion.mjs';
import { LipsyncController } from '../avatar/lipsync.js';
import { loadCharacter, validateImageBuffer, validateVrmBuffer } from '../avatar/character.mjs';
import { anchorPose, validPose } from '../avatar/locomotion.mjs';

export async function loadModelPreview(canvas, status, cueButtons) {
  const api = window.pywebview?.api;
  const connected = canvas.isConnected;
  const select = connected ? document.getElementById('avatar-kind') : null;
  const fileInput = connected ? document.getElementById('avatar-file-input') : null;
  const resetBtn = connected ? document.getElementById('btn-avatar-reset') : null;
  const fileFeedback = connected ? document.getElementById('avatar-file-feedback') : null;
  const anchorSelect = connected ? document.getElementById('avatar-anchor') : null;
  const hotkeyHint = connected ? document.getElementById('avatar-hotkey-hint') : null;
  const seatHint = connected ? document.getElementById('avatar-seat-hint') : null;
  const scene = canvas.closest?.('.model-preview');
  scene?.style.setProperty('--seat', SEAT_RATIO * 100 + '%');
  const models = connected ? document.getElementById('avatar-model') : null;
  const credit = connected ? document.getElementById('avatar-credit') : null;
  const scale = connected ? document.getElementById('avatar-scale') : null;
  const scaleValue = connected ? document.getElementById('avatar-scale-value') : null;
  const library = await api?.get_avatar_library?.() || [
    {kind:'3d', model:'astra-vrm', label:'Астра'},
    {kind:'3d', model:'white-haired-girl', label:'White Haired Girl'},
    {kind:'2.5d', model:'astra-portrait', label:'Астра · Параллакс'},
    {kind:'2.5d', model:'kujira', label:'Kujira · LivLiv'},
    {kind:'2d', model:'astra-vector', label:'Астра · Рисунок'},
  ];

  const lipsync = new LipsyncController();
  const abortController = new AbortController();
  const { signal } = abortController;

  let visible = false;
  let disposed = false;
  let loadToken = 0;
  let frameId = null;
  let animationUntil = 0;
  let previousTime = null;
  let viewer = null;
  let cues = null;
  let customFile = null;
  let customLabel = '';
  let state = { kind: '3d', pose: 'standing', ...(await api?.get_avatar?.() || {}) };
  if (canvas.parentElement) canvas.parentElement.style.position = 'relative';

  function setFileNote(message = '', isError = false) {
    if (!fileFeedback) return;
    fileFeedback.textContent = message;
    fileFeedback.dataset.tone = isError ? 'error' : '';
  }

  function showSeat(detail) {
    if (!scene) return;
    const seated = detail.pose === 'sitting';
    const onBar = (detail.seat || detail.anchor || anchorSelect?.value) === 'taskbar_sit';
    const next = !seated ? '' : onBar ? 'taskbar' : 'window';
    if (scene.dataset.seat !== next) {
      scene.dataset.seat = next;
      viewer?.resize();
    }
    if (seatHint) {
      seatHint.hidden = !seated;
      seatHint.textContent = !seated ? '' : onBar
        ? (detail.anchor === 'window' ? 'Над окном мало места. Пока персонаж сидит на панели задач.' :
          'Размер подстраивается под высоту панели, чтобы ступни оставались на экране.')
        : 'Персонаж следует за верхним краем активного окна.';
    }
  }

  function cancelFrame() {
    if (frameId !== null) cancelAnimationFrame(frameId);
    frameId = previousTime = null;
  }

  function releaseViewer() {
    cancelFrame();
    viewer?.dispose();
    viewer = null;
    cues = null;
  }

  function draw(now) {
    frameId = null;
    if (!viewer || !cues || disposed) return;
    const active = now < animationUntil || viewer.pose === 'walking';
    const dt = previousTime === null ? (active ? 1 / 60 : 0.5) : Math.min((now - previousTime) / 1000, 0.1);
    previousTime = now;
    cues.update(dt, now);
    lipsync.applyToVRM(viewer.vrm, cues.surpriseMouth);
    viewer.render(dt, cues);
    if (active) requestFrame();
    else previousTime = null;
  }

  function requestFrame() {
    if (viewer && visible && !document.hidden && !disposed && frameId === null) {
      frameId = requestAnimationFrame(draw);
    }
  }

  function formatStatus(nextState, loadedViewer) {
    const meta = loadedViewer.vrm?.meta;
    const name = customLabel || nextState.label || meta?.name || meta?.title || 'Астра';
    if (nextState.kind === '2d') return 'Астра · 2D';
    if (nextState.kind === '2.5d') {
      return customFile ? `${name} · 2.5D (локальный файл)` : name + ' · 2.5D';
    }
    const ver = meta?.metaVersion === '0' ? '0.0' : '1.0';
    return `${name} · VRM ${ver}`;
  }

  async function load(next) {
    const token = ++loadToken;
    releaseViewer();
    for (const button of cueButtons) button.disabled = true;
    status.textContent = 'Загрузка персонажа…';
    const nextViewer = await loadCharacter(canvas, { ...next, customFile }, true);
    if (token !== loadToken || disposed) {
      nextViewer.dispose();
      return null;
    }
    viewer = nextViewer;
    showSeat({ ...state, ...next });
    if (credit) credit.hidden = viewer.model !== 'kujira';
    cues = new AvatarCues(viewer.vrm);
    status.textContent = formatStatus(next, viewer);
    for (const button of cueButtons) button.disabled = false;
    if (resetBtn) resetBtn.hidden = !customFile;
    requestFrame();
    return viewer;
  }

  function showChoices() {
    if (!models) return;
    const choices = library.filter(item => item.kind === state.kind);
    models.replaceChildren(...choices.map(item => new Option(item.label, item.model)));
    const current = state.model || (state.custom && state.kind === '3d' ? 'white-haired-girl' : choices[0]?.model);
    if (choices.some(item => item.model === current)) models.value = current;
    models.disabled = choices.length < 2;
    if (select) select.value = state.kind;
  }

  async function choose(item) {
    if (!item || disposed) return;
    const prev = { state, customFile, customLabel };
    if (select) select.disabled = true;
    if (models) models.disabled = true;
    customFile = null;
    customLabel = '';
    setFileNote();
    try {
      const next = { ...item, custom: item.model === 'white-haired-girl', pose: state.pose, direction: state.direction };
      if (!await load(next)) return;
      const saved = await api?.set_avatar?.(next.kind, next.model);
      if (saved?.error) throw new Error(saved.error);
      state = { ...next, ...saved, model: next.model };
    } catch (error) {
      state = prev.state;
      customFile = prev.customFile;
      customLabel = prev.customLabel;
      setFileNote(error?.message || 'Не удалось сменить персонажа.', true);
      await load(state).catch(() => {});
    } finally {
      if (select) select.disabled = false;
      showChoices();
    }
  }

  showChoices();
  try {
    await load(state);
  } catch (error) {
    // Without a model selector there is no recovery UI. Let the caller
    // handle the error once loadCharacter has released the failed viewer.
    if (!models || state.kind === '2d') throw error;
    state = { kind: '2d', model: 'astra-vector', pose: state.pose };
    await load(state);
    showChoices();
    setFileNote('Выбранную модель не удалось открыть. Показана встроенная Астра.', true);
  }
  models?.addEventListener('change', () => choose(library.find(item => item.model === models.value)), { signal });

  if (select) {
    select.value = state.kind || '3d';
    select.disabled = false;
    select.addEventListener('change', () => choose(library.find(item => item.kind === select.value)), { signal });
  }

  if (fileInput) {
    if (api?.choose_avatar_file) fileInput.addEventListener('click', async event => {
      event.preventDefault();
      try {
        const item = await api.choose_avatar_file();
        if (!item || disposed) return;
        if (item.error) throw new Error(item.error);
        if (!library.some(entry => entry.model === item.model)) library.push(item);
        await choose(item);
      } catch (error) {
        setFileNote(error?.message || 'Не удалось открыть файл.', true);
      }
    }, { signal });
    fileInput.addEventListener('change', async () => {
      const file = fileInput.files?.[0];
      fileInput.value = '';
      if (!file || disposed) return;
      const lower = (file.name || '').toLowerCase();
      setFileNote('Проверка локального файла…');
      try {
        const buffer = await file.arrayBuffer();
        const isVrm = lower.endsWith('.vrm') || (!file.type.startsWith('image/') && !/\.(png|jpe?g|webp)$/i.test(lower));
        if (isVrm) {
          const meta = validateVrmBuffer(buffer);
          const prevState = { ...state };
          const prevFile = customFile;
          const prevLabel = customLabel;
          customFile = buffer;
          customLabel = meta.title || file.name.replace(/\.vrm$/i, '');
          state = { ...state, kind: '3d' };
          if (select) select.value = '3d';
          try {
            await load(state);
            setFileNote(`Загружен локальный VRM ${meta.version}: ${customLabel}`);
          } catch (loadErr) {
            setFileNote(loadErr?.message || 'Не удалось прочитать модель VRM.', true);
            customFile = prevFile;
            customLabel = prevLabel;
            state = prevState;
            if (select) select.value = prevState.kind;
            await load(prevState).catch(() => {});
            throw loadErr;
          }
        } else {
          validateImageBuffer(buffer);
          const prevState = { ...state };
          const prevFile = customFile;
          const prevLabel = customLabel;
          customFile = new Blob([buffer], { type: file.type || 'image/png' });
          customLabel = file.name.replace(/\.[^.]+$/, '').slice(0, 60) || 'Портрет 2.5D';
          state = { ...state, kind: '2.5d' };
          if (select) select.value = '2.5d';
          try {
            await load(state);
            setFileNote(`Загружен локальный 2.5D портрет: ${customLabel}`);
          } catch (loadErr) {
            setFileNote(loadErr?.message || 'Не удалось прочитать портрет.', true);
            customFile = prevFile;
            customLabel = prevLabel;
            state = prevState;
            if (select) select.value = prevState.kind;
            await load(prevState).catch(() => {});
            throw loadErr;
          }
        }
      } catch (error) {
        setFileNote(error?.message || 'Файл повреждён или имеет неподдерживаемый формат.', true);
      }
    }, { signal });
  }

  if (resetBtn) {
    resetBtn.addEventListener('click', async () => {
      if (!customFile || disposed) return;
      customFile = null;
      customLabel = '';
      setFileNote('Возвращён встроенный персонаж.');
      try {
        await load(state);
      } catch {
        status.textContent = 'Не удалось восстановить встроенного персонажа.';
      }
    }, { signal });
  }

  function applyOverlayHint(detail) {
    if (!detail || typeof detail !== 'object') return;
    if (anchorSelect && ['free', 'taskbar', 'window', 'walk', 'taskbar_sit', 'auto'].includes(detail.anchor)) {
      anchorSelect.value = detail.anchor;
    }
    if (scale && Number.isInteger(detail.scale)) {
      scale.value = detail.scale;
      scaleValue.textContent = detail.scale + '%';
    }
    if (validPose(detail.pose)) {
      state = { ...state, pose: detail.pose, seat: detail.seat, direction: detail.direction || state.direction };
      showSeat(detail);
      viewer?.setPose?.(state.pose);
      if (viewer) viewer.direction = state.direction || 1;
      animationUntil = performance.now() + 850;
      requestFrame();
    }
    if (hotkeyHint && typeof detail.hotkey === 'string' && detail.hotkey.trim()) {
      hotkeyHint.textContent = `Показать или скрыть персонажа можно клавишами ${detail.hotkey.trim()}.`;
    }
  }

  if (anchorSelect) {
    api?.get_overlay_state?.().then(applyOverlayHint).catch(() => {});
    anchorSelect.addEventListener('change', async () => {
      const anchor = anchorSelect.value;
      const pose = anchorPose(anchor);
      state = { ...state, pose, seat: null };
      showSeat({ anchor, pose });
      viewer?.setPose?.(pose);
      animationUntil = performance.now() + 900;
      requestFrame();
      try {
        const res = await api?.set_avatar_anchor?.(anchor, .97);
        if (res) applyOverlayHint(res);
      } catch {
        setFileNote('Привязка показана в предпросмотре.', false);
      }
    }, { signal });
    window.addEventListener('astra-overlay', ({ detail }) => applyOverlayHint(detail), { signal });
  }

  if (scale) {
    scale.addEventListener('input', () => { scaleValue.textContent = scale.value + '%'; }, { signal });
    scale.addEventListener('change', async () => {
      try { await api?.set_avatar_scale?.(Number(scale.value)); }
      catch { setFileNote('Не удалось изменить размер.', true); }
    }, { signal });
  }

  for (const button of cueButtons) {
    button.addEventListener('click', () => {
      if (!cues) return;
      const now = performance.now();
      cues.receive(button.dataset, now);
      api?.avatar_gesture?.(button.dataset.emotion || 'neutral', button.dataset.gesture || 'none');
      animationUntil = now + 3000;
      requestFrame();
    }, { signal });
  }

  const previewBox = canvas.parentElement;
  if (previewBox) {
    previewBox.addEventListener('pointermove', (event) => {
      if (!viewer?.lookAtTarget || !visible) return;
      const rect = previewBox.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const nx = Math.max(-1, Math.min(1, ((event.clientX - rect.left) / rect.width) * 2 - 1));
      const ny = Math.max(-1, Math.min(1, 1 - ((event.clientY - rect.top) / rect.height) * 2));
      viewer.lookAtTarget.position.set(nx * 0.85, 1.35 + ny * 0.45, 2);
      animationUntil = performance.now() + 450;
      requestFrame();
    }, { signal });
    previewBox.addEventListener('pointerleave', () => {
      if (!viewer?.lookAtTarget || !visible) return;
      viewer.lookAtTarget.position.set(0, 1.35, 2);
      animationUntil = performance.now() + 450;
      requestFrame();
    }, { signal });
  }

  window.addEventListener('resize', () => {
    viewer?.resize();
    requestFrame();
  }, { signal });

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) cancelFrame();
    else requestFrame();
  }, { signal });

  return {
    setVisible(show) {
      if (disposed) return;
      visible = Boolean(show);
      if (!visible) {
        loadToken += 1;
        releaseViewer();
      } else if (!viewer) {
        load(state).catch(() => {
          status.textContent = 'Предпросмотр модели недоступен';
        });
      } else {
        viewer.resize();
        requestFrame();
      }
    },
    getViewer() {
      return viewer;
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      loadToken += 1;
      abortController.abort();
      releaseViewer();
      customFile = null;
    },
  };
}
