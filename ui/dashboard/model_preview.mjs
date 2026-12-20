import { AvatarCues, LYING_RATIO, positionTaskbarSeat } from '../avatar/avatar_motion.mjs';
import { LipsyncController } from '../avatar/lipsync.js';
import { KUJIRA, KUJIRA_MINI, WHITE, characterState, loadCharacter, validateImageBuffer, validateVrmBuffer } from '../avatar/character.mjs';
import { anchorPose, isResting, poseForModel, seatInstead, validAnchor, validPose } from '../avatar/locomotion.mjs';

export async function loadModelPreview(canvas, status, cueButtons) {
  const api = window.pywebview?.api;
  const connected = canvas.isConnected;
  const fileInput = connected ? document.getElementById('avatar-file-input') : null;
  const resetBtn = connected ? document.getElementById('btn-avatar-reset') : null;
  const fileFeedback = connected ? document.getElementById('avatar-file-feedback') : null;
  const anchorSelect = connected ? document.getElementById('avatar-anchor') : null;
  const poses = connected ? document.getElementById('avatar-poses') : null;
  const hotkeyHint = connected ? document.getElementById('avatar-hotkey-hint') : null;
  const seatHint = connected ? document.getElementById('avatar-seat-hint') : null;
  const scene = canvas.closest?.('.model-preview');
  const models = connected ? document.getElementById('avatar-model') : null;
  const formats = connected ? document.getElementById('avatar-format') : null;
  const credit = connected ? document.getElementById('avatar-credit') : null;
  const petHint = connected ? document.getElementById('kujira-pet-hint') : null;
  const scale = connected ? document.getElementById('avatar-scale') : null;
  const scaleValue = connected ? document.getElementById('avatar-scale-value') : null;
  const entries = await api?.get_avatar_library?.();
  const library = entries?.length ? entries : [WHITE, KUJIRA];

  const lipsync = new LipsyncController();
  const abortController = new AbortController();
  const { signal } = abortController;

  let visible = false;
  let disposed = false;
  let loadToken = 0;
  let frameId = null;
  let restTimer = null;
  let anchorVersion = 0;
  let animationUntil = 0;
  let previousTime = null;
  let viewer = null;
  let cues = null;
  let customFile = null;
  let customLabel = '';
  let state = { pose: 'standing', ...characterState(await api?.get_avatar?.()) };
  let kujira = state.kind === '2d' ? KUJIRA_MINI : KUJIRA;
  if (canvas.parentElement) canvas.parentElement.style.position = 'relative';

  // Derive the always-visible choices from the same options as the native fallback.
  function syncPoses() {
    if (!poses || !anchorSelect) return;
    poses.disabled = anchorSelect.disabled;
    for (const option of anchorSelect.options) {
      const button = poses.children[option.index];
      button.hidden = option.hidden;
      button.disabled = option.disabled;
      button.setAttribute('aria-pressed', String(option.selected));
    }
  }

  if (poses && anchorSelect) {
    poses.replaceChildren(...Array.from(anchorSelect.options, option => {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.anchor = option.value;
      button.textContent = option.text;
      button.addEventListener('click', () => {
        if (option.selected || option.disabled || anchorSelect.disabled) return;
        anchorSelect.value = option.value;
        anchorSelect.dispatchEvent(new Event('change'));
      }, { signal });
      return button;
    }));
    syncPoses();
    anchorSelect.hidden = true;
    poses.hidden = false;
  }

  function setFileNote(message = '', isError = false) {
    if (!fileFeedback) return;
    fileFeedback.textContent = message;
    fileFeedback.dataset.tone = isError ? 'error' : '';
  }

  function showSeat(detail) {
    if (!scene) return;
    const seated = isResting(detail.pose);
    const lying = detail.pose === 'lying';
    const anchor = detail.anchor || anchorSelect?.value;
    const onBar = seatInstead(detail.seat || anchor) === 'taskbar_sit';
    const next = !seated ? '' : onBar ? 'taskbar' : 'window';
    const edge = positionTaskbarSeat(scene, customFile ? null : detail.model,
      onBar && detail.pose === 'sitting' ? detail.seat_lift : 0);
    scene.style.setProperty('--seat', (lying ? LYING_RATIO : edge) * 100 + '%');
    if (scene.dataset.seat !== next || scene.dataset.pose !== detail.pose) {
      scene.dataset.pose = detail.pose;
      scene.dataset.seat = next;
      viewer?.resize();
    }
    if (seatHint) {
      seatHint.hidden = !seated;
      if (!seated) seatHint.textContent = '';
      else if (onBar && seatInstead(anchor) === 'window') {
        seatHint.textContent = lying ? 'Над окном мало места. Пока Kujira лежит на панели задач.'
          : 'Над окном мало места. Пока персонаж сидит на панели задач.';
      } else if (lying) {
        seatHint.textContent = onBar ? 'Kujira опирается локтями на панель задач.'
          : 'Kujira лежит на верхнем краю окна и перемещается вместе с ним.';
      } else {
        seatHint.textContent = onBar ? 'Размер подстраивается под высоту панели, чтобы ступни оставались на экране.'
          : 'Персонаж следует за верхним краем активного окна.';
      }
    }
  }

  function cancelFrame() {
    if (frameId !== null) cancelAnimationFrame(frameId);
    clearTimeout(restTimer);
    restTimer = frameId = previousTime = null;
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
    else if (viewer.model === 'kujira' && isResting(viewer.pose)) {
      restTimer = setTimeout(requestFrame, 1000 / 15);
    }
    else previousTime = null;
  }

  function requestFrame() {
    clearTimeout(restTimer);
    restTimer = null;
    if (viewer && visible && !document.hidden && !disposed && frameId === null) {
      frameId = requestAnimationFrame(draw);
    }
  }

  function formatStatus(nextState, loadedViewer) {
    const meta = loadedViewer.vrm?.meta;
    const name = customLabel || nextState.label || meta?.name || meta?.title || 'Астра';
    if (nextState.kind === '2d') return name + ' · 2D · Мини';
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
    const kujira = viewer.model === 'kujira' && !customFile;
    if (anchorSelect) {
      if (!kujira) anchorSelect.value = seatInstead(anchorSelect.value);
      for (const opt of anchorSelect.querySelectorAll('[data-kujira-only]')) opt.disabled = opt.hidden = !kujira;
      syncPoses();
    }
    showSeat({ ...state, ...next, pose: viewer.pose, anchor: anchorSelect?.value });
    if (credit) credit.hidden = !kujira;
    if (petHint) petHint.hidden = !kujira;
    cues = new AvatarCues(viewer.vrm);
    status.textContent = formatStatus(next, viewer);
    for (const button of cueButtons) button.disabled = false;
    if (resetBtn) resetBtn.hidden = !customFile;
    requestFrame();
    return viewer;
  }

  function showChoices() {
    if (!models) return;
    if (models.children.length !== library.length) {
      models.replaceChildren(...library.map(item => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'avatar-choice';
        button.dataset.model = item.model;
        button.dataset.kind = item.kind;
        button.setAttribute('aria-label', item.label);
        const name = document.createElement('strong');
        name.textContent = item.label;
        const format = document.createElement('small');
        format.textContent = item.kind === '3d' ? '3D · VRM' : item.model === 'kujira' ? '2D / 2.5D · LivLiv' : '2.5D · Портрет';
        button.append(name, format);
        return button;
      }));
    }
    for (const button of models.children) {
      button.setAttribute('aria-current', String(button.dataset.model === state.model && !customFile));
    }
    if (formats) {
      formats.hidden = state.model !== 'kujira' || Boolean(customFile);
      formats.disabled = false;
      for (const button of formats.children) {
        button.setAttribute('aria-current', String(button.dataset.kind === state.kind));
      }
    }
    models.disabled = false;
  }

  async function choose(item) {
    if (!item || disposed) return;
    const prev = { state, customFile, customLabel };
    if (models) models.disabled = true;
    if (formats) formats.disabled = true;
    if (fileInput) fileInput.disabled = true;
    if (anchorSelect) anchorSelect.disabled = true;
    syncPoses();
    customFile = null;
    customLabel = '';
    setFileNote();
    try {
      const next = { ...item, custom: item.model === 'white-haired-girl', pose: poseForModel(state.pose, item.model),
        direction: state.direction, seat_lift: state.seat_lift,
        seat: item.model === 'kujira' ? state.seat : seatInstead(state.seat) };
      if (!await load(next)) return;
      const saved = await api?.set_avatar?.(next.kind, next.model);
      if (saved?.error) throw new Error(saved.error);
      if (saved?.model && (saved.kind !== next.kind || saved.model !== next.model)) {
        throw new Error('Приложение не подтвердило выбранный формат персонажа.');
      }
      state = { ...next, ...saved, model: next.model, anchor: anchorSelect?.value };
      if (state.model === 'kujira') kujira = state.kind === '2d' ? KUJIRA_MINI : KUJIRA;
    } catch (error) {
      state = prev.state;
      customFile = prev.customFile;
      customLabel = prev.customLabel;
      if (anchorSelect && prev.state.anchor) anchorSelect.value = prev.state.anchor;
      setFileNote(error?.message || 'Не удалось сменить персонажа.', true);
      await load(state).catch(() => {});
    } finally {
      if (anchorSelect) anchorSelect.disabled = false;
      syncPoses();
      if (fileInput) fileInput.disabled = false;
      showChoices();
    }
  }

  try {
    await load(state);
  } catch (error) {
    // Without a model selector there is no recovery UI. Let the caller
    // handle the error once loadCharacter has released the failed viewer.
    const fallback = library.find(item => item.model !== state.model && [KUJIRA.model, WHITE.model].includes(item.model));
    if (!models || !fallback) throw error;
    state = { ...characterState(fallback), pose: poseForModel(state.pose, fallback.model) };
    await load(state);
    setFileNote('Не удалось открыть выбранный файл. В предпросмотре показана ' + fallback.label + '.', true);
  }
  showChoices();
  models?.addEventListener('click', event => {
    const model = event.target.closest('button')?.dataset.model;
    if (!model || models.disabled) return;
    if (!customFile && model === state.model) return setFileNote();
    choose(model === 'kujira' ? kujira : library.find(item => item.model === model));
  }, { signal });
  formats?.addEventListener('click', event => {
    const kind = event.target.closest('button')?.dataset.kind;
    if (!kind || formats.disabled || models?.disabled || state.model !== 'kujira' || customFile || state.kind === kind) return;
    choose(kind === '2d' ? KUJIRA_MINI : KUJIRA);
  }, { signal });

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
      const previous = { customFile, customLabel };
      if (models) models.disabled = true;
      if (anchorSelect) anchorSelect.disabled = true;
      syncPoses();
      fileInput.disabled = true;
      setFileNote('Проверка локального файла…');
      try {
        const buffer = await file.arrayBuffer();
        const isVrm = /\.vrm$/i.test(file.name) || (!file.type.startsWith('image/') && !/\.(png|jpe?g|webp)$/i.test(file.name));
        const meta = isVrm ? validateVrmBuffer(buffer) : validateImageBuffer(buffer);
        customFile = isVrm ? buffer : new Blob([buffer], { type: meta.mime });
        customLabel = meta.title || file.name.replace(/\.[^.]+$/, '').slice(0, 60) || 'Портрет';
        try {
          // A browser-only preview never replaces the saved desktop choice.
          await load({ kind: isVrm ? '3d' : '2.5d', pose: poseForModel(state.pose) });
          setFileNote('Открыт локальный файл «' + customLabel + '».');
        } catch (error) {
          customFile = previous.customFile;
          customLabel = previous.customLabel;
          await load(state).catch(() => {});
          throw error;
        }
      } catch (error) {
        setFileNote(error?.message || 'Файл повреждён или имеет неподдерживаемый формат.', true);
      } finally {
        if (anchorSelect) anchorSelect.disabled = false;
        syncPoses();
        fileInput.disabled = false;
        showChoices();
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
        if (anchorSelect && state.anchor) anchorSelect.value = state.anchor;
        await load(state);
        showChoices();
      } catch {
        status.textContent = 'Не удалось восстановить встроенного персонажа.';
      }
    }, { signal });
  }

  function applyOverlayHint(detail) {
    if (!detail || typeof detail !== 'object') return;
    const model = customFile ? null : viewer?.model || state.model;
    if (anchorSelect && validAnchor(detail.anchor)) {
      anchorSelect.value = model === 'kujira' ? detail.anchor : seatInstead(detail.anchor);
      syncPoses();
    }
    if (scale && Number.isInteger(detail.scale)) {
      scale.value = detail.scale;
      scaleValue.textContent = detail.scale + '%';
    }
    if (validPose(detail.pose)) {
      state = { ...state, pose: poseForModel(detail.pose, model), anchor: anchorSelect?.value,
        seat: detail.seat, seat_lift: detail.seat_lift, direction: detail.direction || state.direction };
      showSeat(state);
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
    api?.get_overlay_state?.().then(data => {
      if (!disposed && !anchorVersion) applyOverlayHint(data);
    }).catch(() => {});
    anchorSelect.addEventListener('change', async () => {
      const version = ++anchorVersion;
      const previous = state;
      const anchor = anchorSelect.value;
      applyOverlayHint({ anchor, pose: anchorPose(anchor), seat: null });
      try {
        const res = await api?.set_avatar_anchor?.(anchor, .97);
        if (res?.error) throw new Error(res.error);
        if (!disposed && version === anchorVersion && res) applyOverlayHint(res);
      } catch {
        if (disposed || version !== anchorVersion) return;
        applyOverlayHint({ ...previous, anchor: previous.anchor || 'free' });
        setFileNote('Не удалось сохранить положение персонажа.', true);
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
    let lastMove, distance = 0, lastPet = -Infinity;
    function react(pet) {
      if (!viewer || !cues || !visible) return;
      const now = performance.now();
      viewer.poke?.(pet ? 'pet' : 'tap');
      cues.receive({emotion: 'happy', gesture: pet ? 'none' : 'wave'}, now);
      animationUntil = now + (pet ? 4050 : 2400);
      requestFrame();
    }
    previewBox.addEventListener('click', event => {
      const rect = previewBox.getBoundingClientRect();
      const x = (event.clientX - rect.left)/rect.width, y = (event.clientY - rect.top)/rect.height;
      if (viewer?.hitHead?.(x,y) ?? (x > .2 && x < .8 && y < .4)) react(false);
    }, { signal });
    previewBox.addEventListener('pointermove', (event) => {
      if (!viewer?.lookAtTarget || !visible) return;
      const rect = previewBox.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const nx = Math.max(-1, Math.min(1, ((event.clientX - rect.left) / rect.width) * 2 - 1));
      const ny = Math.max(-1, Math.min(1, 1 - ((event.clientY - rect.top) / rect.height) * 2));
      viewer.lookAtTarget.position.set(nx * 0.85, 1.35 + ny * 0.45, 2);
      const now = performance.now();
      if (viewer.hitHead?.((nx+1)/2,(1-ny)/2)) {
        if (lastMove && now - lastMove.time < 320 && lastMove.token === loadToken) {
          distance += Math.min(30, Math.hypot(event.clientX-lastMove.x, event.clientY-lastMove.y));
          if (distance > Math.min(115,Math.max(36,viewer.headBounds.rx*rect.width*2.4)) && now-lastPet > 2100) {
            lastPet = now;
            distance = 0;
            react(true);
          }
        } else distance = 0;
        lastMove = { x:event.clientX, y:event.clientY, time:now, token:loadToken };
      } else lastMove = null;
      animationUntil = Math.max(animationUntil, now + 450);
      requestFrame();
    }, { signal });
    previewBox.addEventListener('pointerleave', () => {
      if (!viewer?.lookAtTarget || !visible) return;
      viewer.lookAtTarget.position.set(0, 1.35, 2);
      lastMove = null;
      animationUntil = Math.max(animationUntil, performance.now() + 450);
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
