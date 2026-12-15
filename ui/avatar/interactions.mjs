import { anchorPose } from './locomotion.mjs';

export function bindInteractions(controller) {
  const surface = controller.canvas.parentElement;
  const menu = document.getElementById('avatar-menu');
  const bubble = document.getElementById('reaction');
  let pressed, lastTap = 0, recentPet = 0, distance = 0, previous;
  let hideTimer, closeTimer, queued = false, moving = false;
  const api = (name, ...args) => Promise.resolve(controller.api?.[name]?.(...args));

  function react(text, emotion = 'happy', gesture = 'none') {
    bubble.textContent = text;
    bubble.hidden = false;
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => { bubble.hidden = true; }, 1650);
    controller.cues?.receive({ emotion, gesture });
    controller.boostRendering(2700);
    controller.viewer?.poke?.();
  }

  function closeMenu() {
    if (menu.hidden) return;
    menu.hidden = true;
    clearTimeout(closeTimer);
    api('hold_avatar', false).catch(() => {});
    controller.setPose(anchorPose(controller.anchor));
    api('get_overlay_state').then(state => controller.applyOverlayState(state)).catch(() => {});
  }

  function openMenu(event) {
    event?.preventDefault();
    if (!menu.hidden) return closeMenu();
    bubble.hidden = true;
    menu.hidden = false;
    if (controller.pose === 'walking') controller.setPose('standing');
    api('hold_avatar', true).catch(() => {});
    menu.querySelector('button').focus({ preventScroll: true });
    closeTimer = setTimeout(closeMenu, 15000);
  }

  menu.addEventListener('click', async e => {
    const action = e.target.closest('button')?.dataset.action;
    if (!action) return;
    closeMenu();
    try {
      if (action === 'close') return;
      if (action === 'chat') return await api('on_avatar_click');
      if (action === 'wave') return react('Привет!', 'happy', 'wave');
      const result = await api('set_avatar_anchor', action, 0.97);
      controller.applyOverlayState(result || { anchor: action, pose: anchorPose(action) });
    } catch {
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
      if (!menu.hidden || element !== surface || e.clientY - surface.getBoundingClientRect().top > surface.clientHeight * .42) return;
      const now = performance.now();
      if (previous && now - previous.time < 160) {
        distance += Math.min(30, Math.hypot(e.screenX - previous.x, e.screenY - previous.y));
        if (distance > 115 && now - recentPet > 2100) {
          recentPet = now;
          react('Спасибо!', 'happy');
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
        const head = e.clientY - surface.getBoundingClientRect().top < surface.clientHeight * .38;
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
