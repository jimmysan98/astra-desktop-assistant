import { anchorPose, validAnchor } from './locomotion.mjs';

export function bindInteractions(controller) {
  const surface = controller.canvas.parentElement;
  const menu = document.getElementById('avatar-menu');
  const bubble = document.getElementById('reaction');
  let pressed, lastTap = 0, recentPet = -Infinity, distance = 0, previous;
  let hideTimer, closeTimer, queued = false, moving = false;
  const api = (name, ...args) => Promise.resolve(controller.api?.[name]?.(...args));

  function overHead(e, fallback) {
    const rect = surface.getBoundingClientRect();
    if (!rect.width || !rect.height) return false;
    const x = (e.clientX - rect.left) / rect.width;
    const y = (e.clientY - rect.top) / rect.height;
    return controller.viewer?.hitHead?.(x, y) ?? (y < fallback);
  }

  function react(text, emotion = 'happy', gesture = 'none', interaction = 'tap') {
    bubble.textContent = text;
    bubble.hidden = false;
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => { bubble.hidden = true; }, 1650);
    controller.cues?.receive({ emotion, gesture });
    controller.boostRendering(2700);
    controller.viewer?.poke?.(interaction);
  }

  function closeMenu(refresh = true) {
    if (menu.hidden) return;
    menu.hidden = true;
    clearTimeout(closeTimer);
    api('hold_avatar', false).catch(() => {});
    if (refresh && controller.pose === 'standing' && anchorPose(controller.anchor) === 'walking') {
      controller.setPose('walking');
      const anchor = controller.anchor;
      api('get_overlay_state').then(state => {
        if (controller.anchor === anchor && menu.hidden) controller.applyOverlayState(state);
      }).catch(() => {});
    }
  }

  function openMenu(event) {
    event?.preventDefault();
    if (!menu.hidden) return closeMenu();
    bubble.hidden = true;
    for (const button of menu.querySelectorAll('button')) {
      if (button.hasAttribute('data-kujira-only')) button.hidden = controller.viewer?.model !== 'kujira' || !!controller.customFile;
      if (validAnchor(button.dataset.action)) button.setAttribute('aria-pressed', String(button.dataset.action === controller.anchor));
    }
    menu.hidden = false;
    const rect = surface.getBoundingClientRect();
    const half = menu.offsetHeight / 2;
    menu.style.top = Math.max(half, Math.min(innerHeight-half, rect.top+rect.height/2)) + 'px';
    if (controller.pose === 'walking') controller.setPose('standing');
    api('hold_avatar', true).catch(() => {});
    menu.querySelector('button').focus({ preventScroll: true });
    closeTimer = setTimeout(closeMenu, 15000);
  }

  menu.addEventListener('click', async e => {
    const action = e.target.closest('button')?.dataset.action;
    if (!action) return;
    closeMenu(!validAnchor(action));
    try {
      if (action === 'close') return;
      if (action === 'chat') return await api('on_avatar_click');
      if (action === 'wave') return react('Привет!', 'happy', 'wave');
      const result = await api('set_avatar_anchor', action, 0.97);
      if (result?.error) throw new Error(result.error);
      controller.applyOverlayState({ anchor: action, pose: anchorPose(action), ...result });
    } catch {
      api('get_overlay_state').then(state => controller.applyOverlayState(state)).catch(() => {});
      react('Не удалось выполнить действие', 'sad');
    }
  });

  async function move() {
    if (!pressed?.drag) return;
    if (moving) { queued = true; return; }
    moving = true;
    try {
      do {
        queued = false;
        const grab = pressed;
        if (!grab) break;
        if (await api('move_avatar', grab.x, grab.y)) {
          if (controller.anchor !== 'free') controller.applyOverlayState({ anchor: 'free', pose: 'standing' });
        }
      } while (queued);
    } catch {
      react('Не удалось переместить персонажа', 'sad');
    } finally {
      moving = false;
    }
  }

  surface.tabIndex = 0;
  surface.setAttribute('aria-label', 'Персонаж. Enter открывает чат, пробел открывает действия.');
  for (const element of [surface, controller.dragHandle]) {
    element.addEventListener('pointerdown', e => {
      if (e.button !== 0) return;
      if (!menu.hidden) return closeMenu();
      pressed = { id: e.pointerId, startX: e.screenX, startY: e.screenY,
        x: (e.clientX - surface.getBoundingClientRect().left) / surface.clientWidth,
        y: (e.clientY - surface.getBoundingClientRect().top) / surface.clientHeight, drag: false };
      element.setPointerCapture?.(e.pointerId);
    });
    element.addEventListener('pointermove', e => {
      if (pressed && pressed.id === e.pointerId) {
        if (Math.hypot(e.screenX - pressed.startX, e.screenY - pressed.startY) >= 6) pressed.drag = true;
        if (pressed.drag) move();
        return;
      }
      if (!menu.hidden || element !== surface || !overHead(e, .42)) {
        previous = null;
        distance = 0;
        return;
      }
      const now = performance.now();
      // Software composition can coalesce several pointer moves per frame.
      if (previous && now - previous.time < 320) {
        distance += Math.min(30, Math.hypot(e.screenX - previous.x, e.screenY - previous.y));
        const radius = controller.viewer?.headBounds?.rx;
        const strokes = radius ? Math.min(115, Math.max(36, radius * surface.clientWidth * 2.4)) : 115;
        if (distance > strokes && now - recentPet > 2100) {
          recentPet = now;
          react('Спасибо!', 'happy', 'none', 'pet');
          distance = 0;
        }
      } else distance = 0;
      previous = { x: e.screenX, y: e.screenY, time: now };
    });
    element.addEventListener('pointerup', e => {
      if (!pressed || e.pointerId !== pressed.id) return;
      const wasDrag = pressed.drag;
      pressed = null;
      if (wasDrag || element !== surface) return;
      const now = performance.now();
      if (lastTap && now - lastTap < 420) {
        lastTap = 0;
        bubble.hidden = true;
        api('on_avatar_click').catch(() => {});
      } else {
        lastTap = now;
        const head = overHead(e, .38);
        react(head ? 'Привет!' : 'Я слушаю', head ? 'happy' : 'surprised', head ? 'wave' : 'none');
      }
    });
    element.addEventListener('pointercancel', () => { pressed = null; });
  }
  window.addEventListener('contextmenu', openMenu);
  window.addEventListener('keydown', e => {
    if (e.key === 'Escape') closeMenu();
    if (e.target === surface && e.key === ' ') openMenu(e);
    if (e.target === surface && e.key === 'Enter') api('on_avatar_click').catch(() => {});
  });
  window.addEventListener('pagehide', closeMenu);
  return { closeMenu, react };
}
