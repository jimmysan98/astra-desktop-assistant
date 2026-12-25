import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import test from 'node:test';
import { edge, openEdge, until } from './dashboard_edge.mjs';
import { isPCRequest } from '../ui/dashboard/pc_control.mjs';

test('Natural desktop instructions stay private before the first chat write', () => {
  for (const line of ['В блокноте напиши План', 'Открой Блокнот и напиши план',
    'Астра, напиши в Блокноте «Счёт»', 'Перенеси заголовок из браузера в Word',
    'Скопируй из Блокнота в Excel', 'Покажи, где кнопка Поиск', 'Где здесь кнопка Пуск?',
    'Возьми заголовок из Google Chrome и перенеси в Блокнот', 'Напиши сюда «План»',
    'В окне Блокнот напиши текст', 'Напиши в это поле «Версия 1.0».']) {
    assert.ok(isPCRequest(line), line);
  }
  for (const line of ['Напиши рассказ', 'Перенеси встречу на четверг', 'Где живут пингвины?',
    'Как открыть Блокнот?', 'Не нажимай Enter']) assert.equal(isPCRequest(line), false, line);
});

function fixture() {
  const state = { ready: true, mode: 'direct', wake: 'Астра', mic: false, level: 0,
    active: false, message: '', version: 0, model: 'Тестовая модель', cloud: true, kujira: true };
  window.log = [];
  window.pushState = patch => {
    Object.assign(state, patch);
    state.version++;
    window.astraBar.update({ ...state });
    return { ...state };
  };
  window.pywebview = { api: {
    get_avatar: async () => ({ kind: '2.5d', model: 'kujira' }),
    get_overlay_state: async () => ({ command_bar: true, bar_visible: true,
      visible: true, anchor: 'free', pose: 'standing', viewport: [48 / 580, 124 / 826, 483 / 580, 690 / 826] }),
    get_avatar_pc_state: async () => ({ mic: false, active: false }),
    position_pc_bar: async (x, y) => {
      window.dock = [x, y];
      const panel = document.querySelector('#test-panel');
      if (panel) {
        panel.style.left = Math.max(6, Math.min(innerWidth - 554, x * innerWidth - 274)) + 'px';
        panel.style.top = Math.max(6, y * innerHeight - 94) + 'px';
      }
    },
    open_avatar_pc: async () => {
      window.log.push(['restore']);
      avatarController.applyOverlayState({bar_visible: true});
      return true;
    },
    state: async () => ({ ...state }),
    submit: async value => {
      window.log.push(['submit', value]);
      window.pushState({ active: true, message: 'Блокнот · Esc — остановить.' });
      return { queued: true };
    },
    stop: async () => {
      window.log.push(['stop']);
      window.pushState({ active: false, message: 'Остановлено. Управление у вас.' });
    },
    microphone: async mic => window.pushState({ mic, level: mic ? 7 : 0, message: '' }),
    expand: async opened => { window.log.push(['expand', opened]); },
    open_chat: async settings => { window.log.push(['chat', settings]); },
    show_avatar: async () => { window.log.push(['avatar']); return true; },
    hide: async () => { window.log.push(['hide']); },
    set_mode: async mode => { window.pushState({ mode }); return true; },
    forget_model: async () => { window.pushState({ cloud: false }); return true; },
    resolve_permission: async (revision, choice) => {
      window.log.push(['permission', revision, choice]);
      window.pushState({ permission: null, active: false, cloud: choice === 'remember' });
      return true;
    },
  } };
}

async function press(page, selector) {
  const point = await page.evaluate('(() => {const r = document.querySelector(' +
    JSON.stringify(selector) + ').getBoundingClientRect();return {x:r.x+r.width/2, y:r.y+r.height/2}})()');
  for (const type of ['mousePressed', 'mouseReleased']) {
    await page.command('Input.dispatchMouseEvent', { type, ...point, button: 'left', clickCount: 1 });
  }
}

test('Desktop bar opens ready, accepts text, shows progress, stops, listens and changes mode',
  { skip: !existsSync(edge), timeout: 60000 }, async t => {
    const page = await openEdge(t, fixture, process.env.ASTRA_LIVE_SHOTS);
    const { setViewport, navigate, evaluate, click, content, shot } = page;
    await setViewport(548, 94);
    await navigate('dashboard/bar.html');
    await until(() => evaluate('document.activeElement.id === "request"'), 'initial focus');
    const fits = () => evaluate('document.body.scrollWidth <= innerWidth && document.body.scrollHeight <= innerHeight');
    assert.ok(await fits());
    await until(() => evaluate("document.querySelector('#star').naturalWidth > 0"), 'command icon');
    await shot('ready');
    await evaluate('document.querySelector("#request").value="Открой Блокнот и напиши «План»"; document.querySelector("#request").dispatchEvent(new Event("input"))');
    await click('#send');
    await until(() => evaluate('!document.querySelector("#stop").hidden'), 'Stop');
    assert.deepEqual(await evaluate('log'), [['submit', 'Открой Блокнот и напиши «План»']]);
    await shot('working');
    await click('#stop');
    assert.match(await content('#status'), /Остановлено/u);
    await click('#microphone');
    assert.equal(await evaluate('document.querySelector("#microphone").getAttribute("aria-pressed")'), 'false');
    await press(page, '#microphone');
    assert.match(await content('#status'), /Астра/u);
    await shot('listening');
    await click('#options');
    await setViewport(548, 318);
    assert.ok(await fits());
    await shot('options');
    await click('[data-mode="background"]');
    assert.equal(await content('#mode'), 'В фоне');
    await click('#forget');
    assert.ok(await evaluate('document.querySelector("#forget").hidden'));
    await click('[data-mode="review"]');
    assert.equal(await content('#mode'), 'С проверкой');
    await click('[data-mode="direct"]');
    await setViewport(320, 318, 1.25);
    await shot('narrow');
    assert.ok(await fits());
    await click('#example');
    assert.match(await evaluate('document.querySelector("#request").value'), /Блокнот/u);
    await setViewport(320, 94);
    await evaluate('pushState({message:"<script>window.attack=1</script>"})');
    assert.equal(await content('#status'), '<script>window.attack=1</script>');
    assert.equal(await evaluate('window.attack'), undefined);
    assert.ok(await fits());
    await click('#avatar');
    await click('#options');
    await click('#chat');
    await click('#hide');
    assert.deepEqual(await evaluate("log.filter(row=>row[0]!=='expand').slice(-3)"), [['avatar'], ['chat', false], ['hide']]);
    await setViewport(548, 318);
    await click('#options');
    await evaluate('window.astraBar.focus()');
    assert.ok(await evaluate('document.querySelector("#settings").hidden && document.activeElement.id === "request"'));
    await click('#options');
    await evaluate('window.pywebview.api.expand = () => new Promise(resolve => window.finishResize = resolve)');
    await click('#send');
    await until(() => evaluate('!!window.finishResize'), 'native resize');
    await evaluate('window.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape"})); finishResize()');
    await until(() => evaluate('document.querySelector("#stop").hidden'), 'cancel while collapsing');
    assert.equal(await evaluate('log.filter(x => x[0] === "submit").length'), 1);
    assert.match(await evaluate('document.querySelector("#request").value'), /Блокнот/u);
  });

test('Consent is visible, bound to the current disclosure, and requires a real click',
  { skip: !existsSync(edge), timeout: 60000 }, async t => {
    const page = await openEdge(t, fixture, process.env.ASTRA_LIVE_SHOTS);
    const { setViewport, navigate, evaluate, click, shot } = page;
    await setViewport(548, 318);
    await navigate('dashboard/bar.html');
    await until(() => evaluate('document.activeElement.id === "request"'), 'ready');
    for (const [revision, choice] of [[1, 'once'], [2, 'remember'], [3, 'deny']]) {
      const state = { active: true, message: 'Разрешить доступ к приложению?', permission: {
        revision, notice: 'Сервис DeepSeek (DeepSeek Flash) получит запрос и снимки выбранного окна. Только просмотр без мыши и клавиатуры.',
        details: 'Что видишь в окне?\nnotepad.exe — Заметки' + (revision === 1 ? '' : '<img src=x>'),
      } };
      await evaluate('pushState(' + JSON.stringify(state) + ')');
      assert.ok(await evaluate('!document.querySelector("#permission").hidden && !document.querySelector("#remember").checked'));
      assert.ok(await evaluate('!document.querySelector("#details img") && document.querySelector("#options").disabled'));
      if (revision === 1) await shot('permission');
      else await setViewport(320, 288, 2);
      assert.ok(await evaluate('document.querySelector("#allow").getBoundingClientRect().bottom <= innerHeight'));
      await click('#allow');
      assert.equal(await evaluate('log.filter(row=>row[0]==="permission").length'), revision - 1);
      if (choice === 'remember') {
        await press(page, '#remember');
        await evaluate('pushState({ level: 5 })');
        assert.ok(await evaluate('document.querySelector("#remember").checked'));
      }
      await press(page, choice === 'deny' ? '#deny' : '#allow');
      assert.deepEqual(await evaluate('log.at(-1)'), ['permission', revision, choice]);
      assert.ok(await evaluate('document.querySelector("#permission").hidden && document.querySelector("#details").textContent === ""'));
    }
  });

test('The focusable panel replaces the old label above Kujira and follows the head',
  { skip: !existsSync(edge), timeout: 60000 }, async t => {
    const { navigate, evaluate, setViewport, shot, click } = await openEdge(t, fixture, process.env.ASTRA_LIVE_SHOTS);
    await setViewport(580, 826);
    await navigate('avatar/avatar.html');
    await until(() => evaluate('window.avatar?.isReady() && window.dock && !!avatar.getViewer().headBounds'), 'head anchor');
    assert.ok(await evaluate('document.querySelector("#avatar-pc").hidden && document.querySelector("#restore-commands").hidden'));
    // Emulate the second transparent WebView over this page for a combined layout test.
    // The positioning signal, character renderer and both documents are the real ones.
    await evaluate('document.body.style.setProperty("background","#181c24","important");' +
      'const p=document.createElement("iframe"); p.id="test-panel"; p.src="../dashboard/bar.html";' +
      'p.style.cssText="border:0;position:fixed;width:548px;height:94px;z-index:20;color-scheme:dark";' +
      'document.body.append(p); pywebview.api.position_pc_bar(...dock); true');
    await until(() => evaluate('document.querySelector("iframe").contentDocument.querySelector("#mode")?.textContent === "Сразу"'), 'panel');
    await evaluate('document.querySelector("iframe").contentDocument.body.style.background="transparent"; true');
    const fits = () => evaluate('(() => {' +
      'const panel=document.querySelector("iframe").getBoundingClientRect();' +
      'const stage=avatarController.canvas.parentElement.getBoundingClientRect();' +
      'const head=avatar.getViewer().headBounds;' +
      'return panel.top>=0 && panel.left>=0 && panel.right<=innerWidth && panel.bottom < stage.top+head.y*stage.height;' +
      '})()');
    assert.ok(await fits());
    await shot('kujira-commands');
    await evaluate('avatarController.receive({type:"avatar.overlay", caption:{epoch:"8", text:"Готово. Чем ещё помочь?"}});true');
    await until(() => evaluate('!document.querySelector("#avatar-caption").hidden && ' +
      'document.querySelector("#avatar-caption").getBoundingClientRect().top >= document.querySelector("iframe").getBoundingClientRect().bottom'), 'caption below controls');
    await shot('kujira-caption');
    await evaluate('document.querySelector("iframe").hidden=true; avatarController.pcBar.clearCaption();' +
      'avatarController.applyOverlayState({bar_visible:false}); true');
    await until(() => evaluate('!document.querySelector("#restore-commands").hidden'), 'compact shortcut');
    await shot('kujira-collapsed');
    await click('#restore-commands');
    await until(() => evaluate('document.querySelector("#restore-commands").hidden && log.some(e=>e[0]==="restore")'), 'restore');
    await evaluate('document.querySelector("iframe").hidden=false;avatarController.applyOverlayState({pose:"sitting",viewport:[.2,.48,.55,.52], seat_lift:.21});true');
    await until(() => evaluate('dock[1] > .25'), 'sitting');
    assert.ok(await fits());
    assert.ok(await evaluate('document.querySelector("#avatar-pc").hidden'));
    await shot('kujira-seated');
  });
