import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { edge, openEdge, until } from './dashboard_edge.mjs';

const ROOT_DIR = fileURLToPath(new URL('../', import.meta.url));
const PARENT_DIR = dirname(ROOT_DIR);
const PYTHON_EXE = existsSync(join(ROOT_DIR, '.venv', 'Scripts', 'python.exe'))
  ? join(ROOT_DIR, '.venv', 'Scripts', 'python.exe')
  : 'python';

function runPy(code) {
  const out = execFileSync(PYTHON_EXE, ['-c', code], {
    cwd: ROOT_DIR,
    encoding: 'utf8',
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1', PYTHONIOENCODING: 'utf-8' },
  });
  return JSON.parse(out.trim());
}

function makeBarDefaultFixture() {
  const state = {
    ready: true,
    mode: 'direct',
    wake: 'Астра',
    mic: false,
    level: 0,
    active: false,
    message: '',
    version: 0,
    model: 'Тестовая модель',
    cloud: false,
    kujira: true,
  };
  window.__log = [];
  window.__holds = [];
  window.__state = state;
  window.__pushState = (patch) => {
    Object.assign(state, patch);
    state.version += 1;
    window.astraBar.update({ ...state });
    return { ...state };
  };
  window.pywebview = {
    api: {
      state: async () => ({ ...state }),
      submit: async (value) => {
        window.__log.push(['submit', value]);
        window.__pushState({ active: true, message: 'Блокнот · Esc — остановить.' });
        return { queued: true };
      },
      stop: async () => {
        window.__log.push(['stop']);
        window.__pushState({ active: false, message: 'Остановлено. Управление у вас.' });
        return true;
      },
      microphone: async (enabled) => {
        window.__log.push(['microphone', enabled]);
        return window.__pushState({ mic: enabled, level: enabled ? 6 : 0, message: '' });
      },
      expand: async (opened) => {
        window.__log.push(['expand', opened]);
      },
      hold: async (value) => {
        window.__holds.push(value);
      },
      open_chat: async (settings) => {
        window.__log.push(['open_chat', settings]);
      },
      show_avatar: async () => {
        window.__log.push(['show_avatar']);
        return true;
      },
      hide: async () => {
        window.__log.push(['hide']);
      },
      set_mode: async (mode) => {
        window.__pushState({ mode });
        return true;
      },
      forget_model: async () => {
        window.__pushState({ cloud: false });
        return true;
      },
    },
  };
}

function makeDockedAvatarFixture() {
  const barState = {
    ready: true,
    mode: 'direct',
    wake: 'Астра',
    mic: false,
    level: 0,
    active: false,
    message: '',
    version: 0,
    model: 'Тестовая модель',
    cloud: false,
    kujira: true,
  };
  window.__log = [];
  window.__docks = [];
  window.__holds = [];
  window.__pcState = { mic: false, active: false };
  window.pywebview = {
    api: {
      state: async () => ({ ...barState }),
      get_avatar: async () => ({ kind: '2.5d', model: 'kujira' }),
      get_overlay_state: async () => ({
        command_bar: true,
        bar_visible: true,
        visible: true,
        anchor: 'free',
        pose: 'standing',
        scale: 115,
        viewport: [48 / 580, 124 / 826, 483 / 580, 690 / 826],
      }),
      get_avatar_pc_state: async () => ({ ...window.__pcState }),
      open_avatar_pc: async () => {
        window.__log.push('open_avatar_pc');
        avatarController.applyOverlayState({ bar_visible: true });
        return true;
      },
      on_avatar_click: async () => {
        window.__log.push('on_avatar_click');
      },
      toggle_offline_stt: async (enabled) => {
        window.__log.push('mic:' + enabled);
        window.__pcState.mic = enabled;
        return true;
      },
      stop_pc_control: async () => {
        window.__log.push('stop');
        window.__pcState.active = false;
        return true;
      },
      hold_avatar: async (value) => {
        window.__holds.push(value);
      },
      position_pc_bar: async (x, y) => {
        window.__docks.push([x, y]);
        const panel = document.querySelector('#test-panel');
        if (panel) {
          panel.style.left = Math.max(6, Math.min(innerWidth - 554, x * innerWidth - 274)) + 'px';
          panel.style.top = Math.max(6, y * innerHeight - panel.offsetHeight) + 'px';
        }
      },
    },
  };
}

function makeEmbeddedBarFixture() {
  window.__log = [];
  window.__docks = [];
  window.__holds = [];
  window.__pcState = { mic: false, active: false };
  window.pywebview = {
    api: {
      get_avatar: async () => ({ kind: '2.5d', model: 'kujira' }),
      get_overlay_state: async () => ({
        command_bar: false,
        bar_visible: true,
        visible: true,
        anchor: 'free',
        pose: 'standing',
        scale: 115,
        viewport: [0, 56 / 656, 1, 600 / 656],
      }),
      get_avatar_pc_state: async () => ({ ...window.__pcState }),
      open_avatar_pc: async () => {
        window.__log.push('open_avatar_pc');
        return true;
      },
      on_avatar_click: async () => {
        window.__log.push('on_avatar_click');
      },
      toggle_offline_stt: async (enabled) => {
        window.__log.push('mic:' + enabled);
        window.__pcState.mic = enabled;
        return true;
      },
      stop_pc_control: async () => {
        window.__log.push('stop');
        window.__pcState.active = false;
        return true;
      },
      hold_avatar: async (value) => {
        window.__holds.push(value);
      },
    },
  };
}

test('NEON-UI-01 · Профиль по умолчанию запускает Kujira 2.5D при масштабе 115%', () => {
  const result = runPy(`
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, ${JSON.stringify(PARENT_DIR)})
from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.config import MODELS_DIR
with tempfile.TemporaryDirectory(prefix='astra-neon-ui-') as tmp:
    svc = AssistantServices(tmp)
    print(json.dumps({
        "avatar": svc.avatar,
        "avatar_model": svc.avatar_model,
        "avatar_scale": svc.avatar_scale,
        "avatar_anchor": svc.avatar_anchor,
        "pc_mode": svc.pc_mode,
        "white_vrm_exists": (MODELS_DIR / "White_Haired_Girl.vrm").is_file(),
    }))
`);
  assert.deepEqual(
    { avatar: result.avatar, avatar_model: result.avatar_model, avatar_scale: result.avatar_scale },
    { avatar: '2.5d', avatar_model: 'kujira', avatar_scale: 115 },
    `Ожидался старт с Kujira 2.5D 115%, фактически: ${JSON.stringify(result)}`,
  );
});

test('NEON-UI-02 · Ровно одна панель над головой Kujira 2.5D (115%), звезда, подписи и нет старой плашки', {
  skip: !existsSync(edge),
  timeout: 60000,
}, async (t) => {
  const { navigate, evaluate, setViewport } = await openEdge(t, makeDockedAvatarFixture);
  await setViewport(580, 826);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && window.__docks.length > 0 && !!avatar.getViewer().headBounds'), 'kujira ready');

  const avatarCheck = await evaluate(`(() => {
    const legacy = document.getElementById('avatar-pc');
    const restore = document.getElementById('restore-commands');
    return {
      commandBar: avatarController.commandBar,
      legacyHidden: legacy.hidden,
      legacyDisplay: getComputedStyle(legacy).display,
      legacyChildCount: legacy.children.length,
      bodyHasOldLabel: document.body.innerText.includes('Управление ПК'),
      restoreHidden: restore.hidden,
      starImgLoaded: restore.querySelector('img')?.naturalWidth > 0 || false,
    };
  })()`);
  assert.equal(avatarCheck.commandBar, true);
  assert.equal(avatarCheck.legacyHidden, true);
  assert.equal(avatarCheck.legacyDisplay, 'none');
  assert.equal(avatarCheck.legacyChildCount, 0, 'В компактном режиме старая плашка #avatar-pc не должна монтировать дочерние элементы');
  assert.equal(avatarCheck.bodyHasOldLabel, false, 'Старая плашка «Управление ПК» не должна присутствовать в DOM');
  assert.equal(avatarCheck.restoreHidden, true);

  await evaluate(`
    const p = document.createElement('iframe');
    p.id = 'test-panel';
    p.src = '../dashboard/bar.html';
    p.style.cssText = 'border:0;position:fixed;width:548px;height:94px;z-index:20;color-scheme:dark';
    document.body.append(p);
    pywebview.api.position_pc_bar(...window.__docks.at(-1));
    true;
  `);
  await until(() => evaluate('document.querySelector("#test-panel")?.contentDocument?.querySelector("#status")?.textContent?.trim() === "Активное приложение · Ctrl + Alt + A"'), 'panel loaded');

  const panelCheck = await evaluate(`(() => {
    const frame = document.getElementById('test-panel');
    const doc = frame.contentDocument;
    const star = doc.getElementById('star');
    const input = doc.getElementById('request');
    const mic = doc.getElementById('microphone');
    const send = doc.getElementById('send');
    const hide = doc.getElementById('hide');
    const level = doc.querySelector('.level');
    const status = doc.getElementById('status');
    const mode = doc.getElementById('mode');
    const order = [star, input, mic, send, hide].map(el => el.getBoundingClientRect().left);
    const panelRect = frame.getBoundingClientRect();
    const stage = avatarController.canvas.parentElement.getBoundingClientRect();
    const head = avatar.getViewer().headBounds;
    const headY = stage.top + head.y * stage.height;
    return {
      panelCount: document.querySelectorAll('#test-panel').length,
      starLoaded: star.complete && star.naturalWidth > 0 && star.getBoundingClientRect().width > 0,
      placeholder: input.placeholder,
      orderIncreasing: order.every((v, i) => i === 0 || v > order[i - 1]),
      order,
      hasLevel: Boolean(level && level.querySelectorAll('i').length === 5),
      statusText: status.textContent.trim(),
      modeText: mode.textContent.trim(),
      panelAboveHead: panelRect.bottom < headY && panelRect.top >= 0 && panelRect.left >= 0 && panelRect.right <= innerWidth,
      fitsInside: doc.body.scrollWidth <= frame.contentWindow.innerWidth && doc.body.scrollHeight <= frame.contentWindow.innerHeight,
      rects: { panelBottom: panelRect.bottom, headY },
    };
  })()`);
  assert.equal(panelCheck.panelCount, 1);
  assert.equal(panelCheck.starLoaded, true, 'Бирюзовая звезда не загрузилась');
  assert.equal(panelCheck.placeholder, 'Что сделать в приложении?');
  assert.equal(panelCheck.orderIncreasing, true, `Нарушен порядок элементов: ${JSON.stringify(panelCheck.order)}`);
  assert.equal(panelCheck.hasLevel, true);
  assert.equal(panelCheck.statusText, 'Активное приложение · Ctrl + Alt + A');
  assert.equal(panelCheck.modeText, 'Сразу');
  assert.equal(panelCheck.panelAboveHead, true, `Панель перекрывает голову: ${JSON.stringify(panelCheck.rects)}`);
  assert.equal(panelCheck.fitsInside, true, 'Панель переполняет 548x94');
});

test('NEON-UI-03 · Сворачивание, возврат по звезде и стабильность якоря у верхнего края', {
  skip: !existsSync(edge),
  timeout: 60000,
}, async (t) => {
  const { navigate, evaluate, setViewport, click } = await openEdge(t, makeDockedAvatarFixture);
  await setViewport(580, 826);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && window.__docks.length > 0 && !!avatar.getViewer().headBounds'), 'ready');

  const beforeDockY = await evaluate('window.__docks.at(-1)[1]');
  await evaluate('avatarController.applyOverlayState({ bar_visible: false }); true');
  await until(() => evaluate('!document.getElementById("restore-commands").hidden'), 'restore visible');
  const collapsed = await evaluate(`(() => {
    const img = document.querySelector('#restore-commands img');
    return {
      dockY: window.__docks.at(-1)[1],
      starLoaded: Boolean(img && img.complete && img.naturalWidth > 0),
      restoreWidth: document.getElementById('restore-commands').getBoundingClientRect().width,
    };
  })()`);
  assert.equal(collapsed.starLoaded, true, 'Иконка звезды на кнопке возврата не загрузилась');
  assert.ok(collapsed.restoreWidth >= 32);

  await click('#restore-commands');
  await until(() => evaluate('document.getElementById("restore-commands").hidden && window.__log.includes("open_avatar_pc")'), 'restored');
  assert.ok(
    Math.abs(collapsed.dockY - beforeDockY) < 0.01,
    `Сворачивание сдвинуло сохранённый якорь position_pc_bar вверх: before=${beforeDockY.toFixed(4)}, collapsed=${collapsed.dockY.toFixed(4)}`,
  );
});

test('NEON-UI-04 · Смена поз (standing, walking, sitting, lying) и ходьба держат якорь над головой', {
  skip: !existsSync(edge),
  timeout: 60000,
}, async (t) => {
  const { navigate, evaluate, setViewport } = await openEdge(t, makeDockedAvatarFixture);
  await setViewport(580, 826);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !!avatar.getViewer().headBounds'), 'ready');

  const sequence = [
    { pose: 'standing', anchor: 'free', viewport: [48 / 580, 124 / 826, 483 / 580, 690 / 826], lift: 0 },
    { pose: 'walking', anchor: 'walk', viewport: [48 / 580, 124 / 826, 483 / 580, 690 / 826], lift: 0 },
    { pose: 'sitting', anchor: 'taskbar_sit', viewport: [0.2, 0.48, 0.55, 0.52], lift: 0.21 },
    { pose: 'lying', anchor: 'taskbar_lie', viewport: [0.08, 0.52, 0.84, 0.36], lift: 0 },
    { pose: 'standing', anchor: 'free', viewport: [48 / 580, 124 / 826, 483 / 580, 690 / 826], lift: 0 },
  ];
  for (const step of sequence) {
    await evaluate(`avatarController.applyOverlayState(${JSON.stringify({
      anchor: step.anchor,
      pose: step.pose,
      viewport: step.viewport,
      seat_lift: step.lift,
    })}); true`);
    await wait(220);
    await until(() => evaluate('Boolean(avatar.getViewer().headBounds)'), `headBounds in ${step.pose}`);
    const snap = await evaluate(`(() => {
      const dock = window.__docks.at(-1);
      const head = avatar.getViewer().headBounds;
      const stage = avatarController.canvas.parentElement.getBoundingClientRect();
      return {
        pose: avatar.getPose(),
        legacyHidden: document.getElementById('avatar-pc').hidden,
        dock,
        headYNorm: head ? (stage.top + head.y * stage.height) / innerHeight : null,
      };
    })()`);
    assert.equal(snap.pose, step.pose, `Неверная поза для ${step.anchor}`);
    assert.equal(snap.legacyHidden, true);
    assert.ok(snap.dock && snap.dock[0] >= 0 && snap.dock[0] <= 1 && snap.dock[1] >= 0 && snap.dock[1] <= 1);
    assert.ok(snap.headYNorm !== null && snap.dock[1] <= snap.headYNorm + 0.02, `Якорь панели ниже головы в ${step.pose}: ${JSON.stringify(snap)}`);
  }
});

test('NEON-UI-05 · Ввод и отправка текста; отмена по кнопке и Esc не включает микрофон', {
  skip: !existsSync(edge),
  timeout: 60000,
}, async (t) => {
  const { command, navigate, evaluate, setViewport, click } = await openEdge(t, makeBarDefaultFixture);
  await setViewport(548, 94);
  await navigate('dashboard/bar.html');
  await until(() => evaluate('document.activeElement?.id === "request"'), 'focus');

  assert.equal(await evaluate('document.getElementById("send").disabled'), true);
  await evaluate(`{ const el = document.getElementById('request'); el.value = 'Напиши «План»'; el.dispatchEvent(new Event('input')); true; }`);
  assert.equal(await evaluate('document.getElementById("send").disabled'), false);
  await click('#send');
  await until(() => evaluate('!document.getElementById("stop").hidden'), 'stop shown');
  assert.equal(await evaluate('document.getElementById("request").value'), '');
  await click('#stop');
  await until(() => evaluate('document.getElementById("stop").hidden'), 'stop hidden');

  await evaluate(`{ const el = document.getElementById('request'); el.value = 'Нажми Enter'; el.dispatchEvent(new Event('input')); true; }`);
  await click('#send');
  await until(() => evaluate('!document.getElementById("stop").hidden'), 'stop shown 2');
  await command('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await command('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await until(() => evaluate('document.getElementById("stop").hidden'), 'esc stop');

  const log = await evaluate('window.__log');
  assert.equal(log.some(([fn]) => fn === 'microphone'), false, `Отмена не должна включать микрофон: ${JSON.stringify(log)}`);
  assert.deepEqual(
    log.filter(([fn]) => fn === 'submit' || fn === 'stop'),
    [['submit', 'Напиши «План»'], ['stop'], ['submit', 'Нажми Enter'], ['stop']],
  );
});

test('NEON-UI-06 · Отмена pointercancel на «Стоп» не должна залипать staleStop и скрывать «Отправить»', {
  skip: !existsSync(edge),
  timeout: 60000,
}, async (t) => {
  const { navigate, evaluate, setViewport } = await openEdge(t, makeBarDefaultFixture);
  await setViewport(548, 94);
  await navigate('dashboard/bar.html');
  await until(() => evaluate('document.activeElement?.id === "request"'), 'focus');

  const debug = await evaluate(`(() => {
    const before = { v: window.__state.version, active: window.__state.active };
    window.__pushState({ active: true, message: 'Выполняю…' });
    const stop = document.getElementById('stop');
    const mid = { stopHidden: stop.hidden, sendHidden: document.getElementById('send').hidden };
    stop.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerId: 1 }));
    window.dispatchEvent(new PointerEvent('pointercancel', { bubbles: true, pointerId: 1 }));
    window.__pushState({ active: false, message: 'Остановлено.' });
    return {
      before,
      mid,
      stopHidden: stop.hidden,
      sendHidden: document.getElementById('send').hidden,
      hasPointerCancelHandler: typeof window.onpointercancel,
    };
  })()`);
  await wait(80);
  const stuck = await evaluate(`({
    stopHidden: document.getElementById('stop').hidden,
    sendHidden: document.getElementById('send').hidden,
  })`);
  assert.deepEqual(stuck, { stopHidden: true, sendHidden: false }, `staleStop залип после pointercancel: debug=${JSON.stringify(debug)}, stuck=${JSON.stringify(stuck)}`);
});

test('NEON-UI-07 · Встроенный fallback pc_bar.mjs не включает микрофон при клике после снятия задачи (>450 мс)', {
  skip: !existsSync(edge),
  timeout: 60000,
}, async (t) => {
  const { command, navigate, evaluate, setViewport } = await openEdge(t, makeEmbeddedBarFixture);
  await setViewport(420, 656);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && !document.getElementById("avatar-pc").hidden'), 'embedded bar ready');

  await evaluate(`
    window.__pcState.active = true;
    avatarController.receive({ type: 'avatar.overlay', controls: { active: true } });
    true;
  `);
  await wait(80);
  await evaluate(`
    window.__pcState.active = false;
    avatarController.receive({ type: 'avatar.overlay', controls: { active: false } });
    true;
  `);
  await wait(520);
  const xy = await evaluate(`(() => {
    const r = document.getElementById('avatar-pc-mic').getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  await command('Input.dispatchMouseEvent', { type: 'mouseMoved', ...xy, button: 'none', clickCount: 0 });
  await command('Input.dispatchMouseEvent', { type: 'mousePressed', ...xy, button: 'left', clickCount: 1 });
  await command('Input.dispatchMouseEvent', { type: 'mouseReleased', ...xy, button: 'left', clickCount: 1 });
  await wait(120);
  const log = await evaluate('window.__log');
  assert.equal(log.includes('mic:true'), false, `После остановки задачи клик с задержкой 520 мс включил микрофон: ${JSON.stringify(log)}`);
});

test('NEON-UI-08 · Удержание при наборе текста отпускается после отправки и включается при открытии настроек', {
  skip: !existsSync(edge),
  timeout: 60000,
}, async (t) => {
  const { command, navigate, evaluate, setViewport, click } = await openEdge(t, makeBarDefaultFixture);
  await setViewport(548, 94);
  await navigate('dashboard/bar.html');
  await command('Page.bringToFront');
  await until(() => evaluate('document.activeElement?.id === "request"'), 'focus');

  // Двигаем указатель вне #bar, чтобы не срабатывал :hover.
  await command('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 0, y: 0, button: 'none', clickCount: 0 });
  const focusDiag = await evaluate(`(() => {
    const el = document.getElementById('request');
    window.focus();
    el.focus();
    el.value = 'Тестовая команда';
    el.dispatchEvent(new Event('input', { bubbles: true }));
    return { hasFocus: document.hasFocus(), hover: document.querySelector('#bar').matches(':hover'), len: el.value.length };
  })()`);
  await wait(50);
  const holdsAfterType = await evaluate('window.__holds.slice()');
  assert.equal(holdsAfterType.at(-1), true, `Набор текста должен включать hold(true): diag=${JSON.stringify(focusDiag)}, holds=${JSON.stringify(holdsAfterType)}`);

  await click('#send');
  await wait(80);
  const holdsAfterSubmit = await evaluate('window.__holds.slice()');
  assert.equal(
    holdsAfterSubmit.at(-1),
    false,
    `После отправки (очистка input.value) hold не сброшен в false: ${JSON.stringify(holdsAfterSubmit)}`,
  );

  await evaluate('window.__holds.length = 0; window.__pushState({ active: false }); true');
  await evaluate('document.getElementById("options").click(); true');
  await wait(80);
  const holdsAfterExpand = await evaluate('window.__holds.slice()');
  assert.equal(
    holdsAfterExpand.at(-1),
    true,
    `Открытие настроек с клавиатуры/без hover не включает hold(true): ${JSON.stringify(holdsAfterExpand)}`,
  );
});

test('NEON-UI-09 · Во время удержания идущей Kujira (hold=true) поза не должна продолжать шагать на месте', () => {
  const res = runPy(`
import json, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
sys.path.insert(0, ${JSON.stringify(PARENT_DIR)})
from astra_assistant.app import overlay
motion = overlay.DesktopMotion()
work = (0, 106, 1920, 1032)
bounds = (0, 0, 1920, 1080)
where1, pose1, iv1 = motion.step(1.0, "walk", True, work, bounds, None, (483, 690), 0.97, size_percent=115)
where2, pose2, iv2 = motion.step(1.5, "walk", False, work, bounds, None, (483, 690), 0.97, size_percent=115)
print(json.dumps({"where1": where1, "where2": where2, "pose1": pose1, "pose2": pose2, "iv1": iv1, "iv2": iv2}))
`);
  assert.equal(res.where1[0], res.where2[0], 'Окно не должно сдвигаться при удержании');
  assert.equal(res.iv2, 0, 'Таймер движения должен останавливаться при удержании');
  assert.equal(res.pose2, 'standing', `При удержании (hold=true) Kujira продолжает цикл walking на месте: ${JSON.stringify(res)}`);
});

test('NEON-UI-10 · Субтитры под панелью, XSS, порядок эпох, разрыв WS и отсутствие перекрытия настройками', {
  skip: !existsSync(edge),
  timeout: 60000,
}, async (t) => {
  const { navigate, evaluate, setViewport } = await openEdge(t, makeDockedAvatarFixture);
  await setViewport(580, 826);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('window.avatar?.isReady() && window.__docks.length > 0'), 'ready');
  await evaluate(`
    const p = document.createElement('iframe');
    p.id = 'test-panel';
    p.src = '../dashboard/bar.html';
    p.style.cssText = 'border:0;position:fixed;width:548px;height:94px;z-index:20;color-scheme:dark';
    document.body.append(p);
    pywebview.api.position_pc_bar(...window.__docks.at(-1));
    true;
  `);
  await until(() => evaluate('Boolean(document.querySelector("#test-panel")?.contentDocument?.getElementById("bar"))'), 'iframe ready');

  await evaluate(`avatarController.receive({ type: 'avatar.overlay', caption: { epoch: '10', text: 'Привет! <img src=x onerror="window.__xss=1">' } }); true`);
  await until(() => evaluate('!document.getElementById("avatar-caption").hidden'), 'caption shown');
  const cap = await evaluate(`(() => {
    const c = document.getElementById('avatar-caption');
    const p = document.getElementById('test-panel').getBoundingClientRect();
    const r = c.getBoundingClientRect();
    return {
      text: c.textContent.trim(),
      hasImg: Boolean(c.querySelector('img')),
      xss: window.__xss ?? null,
      pointerEvents: getComputedStyle(c).pointerEvents,
      belowPanel: r.top >= p.bottom,
      inside: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight,
    };
  })()`);
  assert.equal(cap.xss, null);
  assert.equal(cap.hasImg, false);
  assert.equal(cap.pointerEvents, 'none');
  assert.equal(cap.belowPanel, true);
  assert.equal(cap.inside, true);

  await evaluate(`
    avatarController.receive({ type: 'avatar.overlay', caption: { epoch: '9', text: 'Старая эпоха' } });
    avatarController.receive({ type: 'avatar.overlay', caption: { epoch: '10', text: '', interrupted: true } });
    true;
  `);
  await wait(80);
  assert.equal(await evaluate('document.getElementById("avatar-caption").hidden'), true);

  await evaluate(`
    avatarController.receive({ type: 'avatar.overlay', caption: { epoch: '11', text: 'Речь при раскрытых настройках' } });
    document.getElementById('test-panel').style.height = '318px';
    avatarController.applyOverlayState({ bar_height: 318 });
    pywebview.api.position_pc_bar(...window.__docks.at(-1));
    true;
  `);
  await wait(80);
  const overlap = await evaluate(`(() => {
    const c = document.getElementById('avatar-caption').getBoundingClientRect();
    const p = document.getElementById('test-panel').getBoundingClientRect();
    return { captionTop: c.top, expandedBottom: p.bottom, hidden: document.getElementById('avatar-caption').hidden };
  })()`);
  assert.ok(
    overlap.hidden || overlap.captionTop >= overlap.expandedBottom,
    `Раскрытая панель (318 px) перекрывает субтитр: ${JSON.stringify(overlap)}`,
  );
});

test('NEON-UI-11 · Панель bar.html на DPI 100–200% и малых/узких высотах без обрезки кнопок', {
  skip: !existsSync(edge),
  timeout: 60000,
}, async (t) => {
  const { navigate, evaluate, setViewport } = await openEdge(t, makeBarDefaultFixture);
  await navigate('dashboard/bar.html');
  await until(() => evaluate('Boolean(window.astraBar)'), 'bar ready');

  const overflows = [];
  for (const dpr of [1, 1.25, 1.5, 1.75, 2]) {
    for (const width of [548, 445, 360, 320]) {
      await setViewport(width, 94, dpr);
      await evaluate('if (!document.getElementById("settings").hidden) document.getElementById("options").click(); true');
      await wait(40);
      const col = await evaluate('({ sw: document.body.scrollWidth, iw: innerWidth, sh: document.body.scrollHeight, ih: innerHeight })');
      if (col.sw > col.iw || col.sh > col.ih) overflows.push(`collapsed ${width}x94@${dpr}: ${JSON.stringify(col)}`);
    }
    // На мониторе 600 px при 200% DPI command_bar_rect ограничивает высоту до 288 CSS px.
    const expHeight = dpr === 2 ? 288 : 318;
    await setViewport(320, expHeight, dpr);
    await evaluate('if (document.getElementById("settings").hidden) document.getElementById("options").click(); true');
    await wait(60);
    const exp = await evaluate(`(() => {
      const footer = document.querySelector('#settings footer').getBoundingClientRect();
      return { sw: document.body.scrollWidth, iw: innerWidth, sh: document.body.scrollHeight, ih: innerHeight, footerBottom: footer.bottom };
    })()`);
    if (exp.sw > exp.iw || exp.sh > exp.ih || exp.footerBottom > exp.ih) {
      overflows.push(`expanded 320x${expHeight}@${dpr}: ${JSON.stringify(exp)}`);
    }
  }
  assert.deepEqual(overflows, [], `Обнаружено переполнение/обрезка панели: ${overflows.join('; ')}`);
});

test('NEON-UI-12 · Два монитора, отрицательные координаты и DPI 100–200% (геометрия свёрнутой панели)', () => {
  const res = runPy(`
import json, sys
from pathlib import Path
sys.path.insert(0, ${JSON.stringify(PARENT_DIR)})
from astra_assistant.app import overlay
issues = []
monitors = [
    ("primary-1080p", (0, 0, 1920, 1032), (0, 0, 1920, 1080)),
    ("left-neg-xy", (-1280, -150, 0, 530), (-1280, -150, 0, 578)),
    ("top-neg-y", (0, -1080, 1920, -48), (0, -1080, 1920, 0)),
    ("right-768p", (1920, 0, 3286, 720), (1920, 0, 3286, 768)),
]
for name, work, bounds in monitors:
    for dpi in (96, 120, 144, 168, 192):
        scale = dpi / 96
        base = tuple(round(d * scale * 115 / 100) for d in (420, 600))
        headroom = min(round((overlay.BAR_HEIGHT + 12) * scale), (work[3] - work[1]) // 3)
        w_adj = (work[0], work[1] + headroom, work[2], work[3])
        for anchor in ("free", "taskbar", "walk", "taskbar_sit", "taskbar_lie"):
            m = overlay.DesktopMotion()
            where, pose, _ = m.step(1.0, anchor, True, w_adj, bounds, None, base, 0.97, size_percent=115)
            host, vp = overlay.control_viewport(where, base, bounds, headroom, min_width=round(248*scale), caption_space=round(96*scale))
            panel = overlay.command_bar_rect(host, vp, work, scale, None, False)
            px, py, pw, ph = panel
            hx, hy, hw, hh = host
            if not (work[0] <= px and px + pw <= work[2] and work[1] <= py and py + ph <= work[3]):
                issues.append(f"{name} dpi={dpi} {anchor}: panel {panel} outside work {work}")
            if not (bounds[0] <= hx and hx + hw <= bounds[2] and bounds[1] <= hy and hy + hh <= bounds[3]):
                issues.append(f"{name} dpi={dpi} {anchor}: host {host} outside bounds {bounds}")
print(json.dumps({"issues": issues}))
`);
  assert.deepEqual(res.issues, [], res.issues.join('\n'));
});

test('NEON-UI-13 · Перетаскивание на второй монитор (отрицательные координаты, разный DPI, async move)', () => {
  const res = runPy(`
import ctypes as ct, json, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
sys.path.insert(0, ${JSON.stringify(PARENT_DIR)})
from astra_assistant.app import overlay

def assign(rect, vals):
    rect.left, rect.top, rect.right, rect.bottom = vals
    return True

# Монитор 1 (основной): 96 DPI (100%), Монитор 2 (слева): 192 DPI (200%)
monitors = {1: ((0, 0, 1920, 1080), (0, 0, 1920, 1032)), 2: ((-1920, 0, 0, 1080), (-1920, 0, 0, 1032))}
user = Mock()
user.GetForegroundWindow.return_value = 0
user.GetDpiForWindow.return_value = 96  # hwnd всё ещё отчитывает DPI старого монитора до обработки WM_DPICHANGED
user.GetCursorPos.side_effect = lambda ptr: (setattr(ptr._obj, 'x', -600), setattr(ptr._obj, 'y', 500), True)[2]
user.MonitorFromPoint.side_effect = lambda pt, _: 2 if pt.x < 0 else 1
user.MonitorFromWindow.return_value = 1  # SWP_ASYNCWINDOWPOS ещё не применил перенос
user.GetMonitorInfoW.side_effect = lambda h, ptr: (assign(ptr._obj.monitor, monitors[h][0]) and assign(ptr._obj.work, monitors[h][1]))
overlay_mod = overlay
orig_user, orig_win = overlay_mod.user, overlay_mod.WINDOWS
try:
    overlay_mod.user = user
    overlay_mod.WINDOWS = False
    overlay_mod._monitor_dpi = lambda monitor, hwnd: {1: 96, 2: 192}[monitor]
    bar = SimpleNamespace(_hwnd=99, _held=False, _expanded=False, _visible=True)
    ov = overlay_mod.DesktopOverlay(SimpleNamespace(command_bar=bar))
    ov.hwnd = 5
    ov.thread = SimpleNamespace(is_alive=lambda: True)
    ov.restore("free", 115)
    assert ov.move_to_cursor(0.5, 0.5)
    ov._update()
    first_host = ov._applied
    first_panel = ov._bar_applied
    ov._update()
    second_host = ov._applied
    second_panel = ov._bar_applied
    print(json.dumps({
        "first_host": first_host,
        "first_panel": first_panel,
        "second_host": second_host,
        "second_panel": second_panel,
    }))
finally:
    overlay_mod.user, overlay_mod.WINDOWS = orig_user, orig_win
`);
  assert.ok(res.first_host[0] < 0, `Первый перенос не попал на левый монитор: ${JSON.stringify(res)}`);
  assert.ok(
    res.second_host[0] < 0,
    `После async SWP_ASYNCWINDOWPOS повторный _update() отбросил Kujira обратно на основной монитор: first=${JSON.stringify(res.first_host)}, second=${JSON.stringify(res.second_host)}`,
  );
  assert.equal(
    res.first_panel[2],
    overlayExpectedWidth200(),
    `Панель на мониторе 2 (192 DPI) посчитана по DPI 96 вместо 192`,
  );
});

function overlayExpectedWidth200() {
  return 548 * 2;
}

test('NEON-UI-14 · Раскрытие настроек (expanded=True) на 115% при DPI 125–200% не перекрывает голову Kujira', () => {
  const res = runPy(`
import json, sys
from pathlib import Path
sys.path.insert(0, ${JSON.stringify(PARENT_DIR)})
from astra_assistant.app import overlay
overlaps = []
work, bounds = (0, 0, 1920, 1032), (0, 0, 1920, 1080)
for dpi in (120, 144, 168, 192):
    scale = dpi / 96
    base = tuple(round(d * scale * 115 / 100) for d in (420, 600))
    headroom = overlay.panel_headroom(work, scale, expanded=True)
    w_adj = (work[0], work[1] + headroom, work[2], work[3])
    where, _, _ = overlay.DesktopMotion().step(1.0, "free", True, w_adj, bounds, None, base, 0.97, size_percent=115)
    host, vp = overlay.control_viewport(where, base, bounds, headroom, min_width=round(248*scale), caption_space=round(96*scale))
    panel = overlay.command_bar_rect(host, vp, work, scale, None, True)
    fig_top = host[1] + vp[1] * host[3]
    if panel[1] + panel[3] > fig_top + 2:
        overlaps.append(f"dpi={dpi}({int(scale*100)}%): panel_bottom={panel[1]+panel[3]} > fig_top={fig_top:.1f}")
print(json.dumps({"overlaps": overlaps}))
`);
  assert.deepEqual(res.overlaps, [], `Раскрытая панель перекрывает верх фигуры: ${res.overlaps.join('; ')}`);
});

test('NEON-UI-15 · Устаревший _bar_anchor не переносится после place() / set_scale()', () => {
  const res = runPy(`
import json, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, ${JSON.stringify(PARENT_DIR)})
from astra_assistant.app import overlay
ov = overlay.DesktopOverlay(SimpleNamespace())
ov.position_bar(0.2, 0.85)
before = ov._bar_anchor
ov.place("free")
after_place = ov._bar_anchor
ov.position_bar(0.2, 0.85)
ov.set_scale(115)
after_scale = ov._bar_anchor
print(json.dumps({"before": before, "after_place": after_place, "after_scale": after_scale}))
`);
  assert.equal(res.after_place, null, `place("free") не сбросил _bar_anchor: ${JSON.stringify(res)}`);
  assert.equal(res.after_scale, null, `set_scale(115) не сбросил _bar_anchor: ${JSON.stringify(res)}`);
});

test('NEON-UI-16 · Снятие задачи внешним Esc прямо перед кликом по «Стоп» не должно случайно отправить текст', {
  skip: !existsSync(edge),
  timeout: 60000,
}, async (t) => {
  const { command, navigate, evaluate, setViewport } = await openEdge(t, makeBarDefaultFixture);
  await setViewport(548, 94);
  await navigate('dashboard/bar.html');
  await until(() => evaluate('document.activeElement?.id === "request"'), 'focus');

  // Пользователь набрал текст в поле, пока задача активна; затем задача снимается хуком Esc прямо перед кликом по #stop.
  await evaluate(`
    const el = document.getElementById('request');
    el.value = 'Случайная команда';
    el.dispatchEvent(new Event('input'));
    window.__pushState({ active: true, message: 'Выполняю…' });
    true;
  `);
  await wait(40);
  const stopXY = await evaluate(`(() => {
    const r = document.getElementById('stop').getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  await evaluate('window.__pushState({ active: false, message: "Остановлено. Управление у вас." }); true');
  await command('Input.dispatchMouseEvent', { type: 'mouseMoved', ...stopXY, button: 'none', clickCount: 0 });
  await command('Input.dispatchMouseEvent', { type: 'mousePressed', ...stopXY, button: 'left', clickCount: 1 });
  await command('Input.dispatchMouseEvent', { type: 'mouseReleased', ...stopXY, button: 'left', clickCount: 1 });
  await wait(80);
  const log = await evaluate('window.__log');
  assert.equal(
    log.some(([fn]) => fn === 'submit'),
    false,
    `Клик по месту кнопки «Стоп» сразу после внешнего снятия задачи отправил текст: ${JSON.stringify(log)}`,
  );
  assert.equal(
    log.some(([fn]) => fn === 'microphone'),
    false,
    `Клик по месту кнопки «Стоп» включил микрофон: ${JSON.stringify(log)}`,
  );
});

test('NEON-UI-17 · clear_pointer_path не должен сдвигать панель команд в область панели задач', () => {
  const res = runPy(`
import json, sys
from pathlib import Path
sys.path.insert(0, ${JSON.stringify(PARENT_DIR)})
from astra_assistant.app import overlay
bounds = (0, 0, 1920, 1080)
work = (0, 0, 1920, 1032)
host = (1000, 350, 480, 682)
panel = (966, 256, 548, 94)
# Точки закрывают левый/правый/верхний сдвиг, оставляя только сдвиг вниз (dy = +48 px)
# — прямо в область taskbar (y > 1032).
points = [(500, 260), (1400, 260)]
new_host, new_panel = overlay.clear_pointer_path(host, panel, work, points)
print(json.dumps({"work": work, "bounds": bounds, "host": host, "panel": panel, "new_host": new_host, "new_panel": new_panel}))
`);
  assert.ok(
    res.new_host[1] + res.new_host[3] <= res.work[3] && res.new_panel[1] + res.new_panel[3] <= res.work[3],
    `clear_pointer_path сдвинул окна в область taskbar (y > ${res.work[3]}): ${JSON.stringify(res)}`,
  );
});

test('NEON-UI-18 · Панель на мониторе 2 (192 DPI) масштабируется по DPI целевого монитора, а не старого hwnd (96 DPI)', () => {
  const res = runPy(`
import json, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
sys.path.insert(0, ${JSON.stringify(PARENT_DIR)})
from astra_assistant.app import overlay

def assign(rect, vals):
    rect.left, rect.top, rect.right, rect.bottom = vals
    return True

monitors = {1: ((0, 0, 1920, 1080), (0, 0, 1920, 1032)), 2: ((-1920, 0, 0, 1080), (-1920, 0, 0, 1032))}
user = Mock()
user.GetForegroundWindow.return_value = 0
user.GetDpiForWindow.return_value = 96
user.GetCursorPos.side_effect = lambda ptr: (setattr(ptr._obj, 'x', -600), setattr(ptr._obj, 'y', 500), True)[2]
user.MonitorFromPoint.side_effect = lambda pt, _: 2 if pt.x < 0 else 1
user.MonitorFromWindow.return_value = 2
user.GetMonitorInfoW.side_effect = lambda h, ptr: (assign(ptr._obj.monitor, monitors[h][0]) and assign(ptr._obj.work, monitors[h][1]))
orig_user, orig_win = overlay.user, overlay.WINDOWS
try:
    overlay.user, overlay.WINDOWS = user, False
    overlay._monitor_dpi = lambda monitor, hwnd: {1: 96, 2: 192}[monitor]
    bar = SimpleNamespace(_hwnd=99, _held=False, _expanded=False, _visible=True)
    ov = overlay.DesktopOverlay(SimpleNamespace(command_bar=bar))
    ov.hwnd = 5
    ov.thread = SimpleNamespace(is_alive=lambda: True)
    ov.restore("free", 115)
    assert ov.move_to_cursor(0.5, 0.5)
    ov._update()
    print(json.dumps({"host": ov._applied, "panel": ov._bar_applied}))
finally:
    overlay.user, overlay.WINDOWS = orig_user, orig_win
`);
  assert.equal(
    res.panel[2],
    548 * 2,
    `Ширина панели на мониторе 2 (192 DPI) посчитана по старому DPI 96: panel=${JSON.stringify(res.panel)}`,
  );
});
