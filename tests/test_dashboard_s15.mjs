import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import test from 'node:test';
import { edge, openEdge, until } from './dashboard_edge.mjs';

const options = { skip: !existsSync(edge), timeout: 60000 };
const shots = process.env.ASTRA_TEST_SHOTS_DIR;

function fixture() {
  const rows = [
    { phrase: 'Пора за работу', action: 'say', target: 'Давай начнём с самого важного.', enabled: true },
    { phrase: 'Открой почту', action: 'url', target: 'https://example.org/mail', enabled: true },
    { phrase: 'Хочу играть', action: 'steam', target: '570', enabled: false },
    { phrase: 'Запусти редактор', action: 'app', target: 'C:\\Мои программы\\Редактор.exe', enabled: true },
  ];
  window.qa = { runs: [], saves: [], flows: [], fail: false };
  window.pywebview = { api: {
    save_note_markdown: async (tab, content) => {
      (qa.exports ||= []).push([tab,content]);
      if (qa.exportMode === 'slow') return new Promise(resolve => { qa.exportReady = resolve; });
      if (qa.exportMode === 'cancel') return {cancelled:true};
      if (qa.exportMode === 'error') return {error:'Нет доступа к папке.'};
      return {ok:true, name:tab==='ideas' ? 'Идеи.md' : 'Покупки.md'};
    },
    get_settings: async () => ({ theme: localStorage.getItem('astra_saved_theme') || 'obsidian', mode: 'chat', voice: 'xenia' }),
    get_profile: async () => ({ name: '', city: '', persona: '', provider: 'none', model: '', volume: 100,
      microphone: '', wake_name: 'Астра', wake_only: true, memory: false, web: false, auto_city: false,
      offline: true, native: false, keys: {}, mcp_url: '', mcp_tools: '', folder: '' }),
    get_audio_input_state: async () => ({ available: false, running: false, devices: [], selected: '', active: '', error: '' }),
    get_offline_stt_state: async () => ({ available: false, running: false, error: '' }),
    get_click_through: async () => false,
    get_commands: async () => JSON.parse(localStorage.getItem('qa-rows') || 'null') ?? rows,
    choose_command_file: async () => 'C:\\Мои программы\\Редактор.exe',
    save_commands: async (next) => {
      if (qa.fail) return { error: 'Нет места на диске' };
      localStorage.setItem('qa-rows', JSON.stringify(next));
      qa.saves.push(next);
      return { ok: true };
    },
    run_command: async (phrase, announce) => { qa.runs.push(phrase); qa.announce = announce; return { ok: true }; },
    execute_flow: async (payload) => { qa.flows.push(payload); return { success: false, error: 'Тестовый отказ', executed_nodes: [], log: [] }; },
  } };
  window.el = id => document.getElementById(id);
  window.fill = (id, value) => {
    el(id).value = value;
    el(id).dispatchEvent(new Event('input', { bubbles: true }));
  };
  window.overflow = selector => [...document.querySelectorAll(selector)].filter(node =>
    node.clientWidth && node.scrollWidth > node.clientWidth + 2).map(node => node.id || node.className);
}

async function dashboard(t, name) {
  const browser = await openEdge(t, fixture, shots);
  await browser.setViewport(1080, 720);
  await browser.navigate('dashboard/dashboard.html?tab=' + name);
  await until(() => browser.evaluate('document.querySelector(".tab-pane.active")?.id === "tab-' + name + '"'), name);
  return browser;
}

function assertClean(events, origin) {
  assert.deepEqual(events.filter(e => e.method === 'Runtime.exceptionThrown').map(e => e.params.exceptionDetails.exception?.description), []);
  const http = events.filter(e => e.method === 'Network.requestWillBeSent').map(e => e.params.request.url);
  assert.deepEqual(http.filter(url => /^https?:/.test(url) && !url.startsWith(origin + '/')), []);
}

test('Commands · spoken launch, voice, custom and silent replies, restore default', options, async t => {
  const {events, origin, evaluate:read, setViewport, navigate, click, shot, content} = await dashboard(t, 'flows');
  await until(() => read("el('command-list').children.length === 4"), 'commands');
  assert.ok(await read("el('command-before').hidden"));
  await click('[data-command-index="2"]');
  await click('#command-enabled');
  assert.ok(await read("!el('command-before').hidden && el('command-announce').checked"));
  assert.equal(await read("el('command-reply').placeholder"), 'Сейчас открою игру.');
  assert.match(await content('#command-voice-name'), /Локально.*Ксения/);
  await read("fill('command-reply','Хорошо, открываю игру.')");
  await click('#command-save');
  await until(() => read("qa.saves.at(-1)?.[2].reply === 'Хорошо, открываю игру.'"), 'custom reply saved');
  await click('[data-command-index="0"]');
  await read("dispatchEvent(new CustomEvent('astra-profile',{detail:{wake_name:'Луна',wake_only:false}}))");
  await click('[data-command-index="2"]');
  assert.match(await content('#command-feedback'), /Луна, Хочу играть/);
  await shot('command-launch');
  await click('#command-run');
  await click('#command-confirm-ok');
  await until(() => read("qa.announce === true"), 'manual button queues speech too');
  await click('#command-announce');
  await click('#command-save');
  await until(() => read("qa.saves.at(-1)?.[2].reply === ''"), 'silent command');
  await navigate('dashboard/dashboard.html?tab=flows&reload=1');
  await until(() => read("el('command-list').children.length === 4"), 'commands reloaded');
  await click('[data-command-index="2"]');
  assert.ok(await read("!el('command-announce').checked && el('command-reply').disabled"));
  await click('#command-announce');
  await click('#command-save');
  await until(() => read("qa.saves.length && !('reply' in qa.saves.at(-1)[2])"), 'restore default');
  for (const [width,height] of [[1024,640],[819,512],[655,512]]) {
    await setViewport(width,height);
    assert.deepEqual(await read('overflow(".command-canvas,.command-reply-head,.command-foot,.command-node")'), []);
    assert.ok(await read("el('command-save').getBoundingClientRect().bottom <= document.querySelector('.astra-utility').getBoundingClientRect().top"));
    if (width === 819) await shot('command-launch-narrow');
  }
  await click('#command-voice');
  assert.ok(await read("el('tab-voice').classList.contains('active')"));
  assertClean(events, origin);
});

test('Notes · Markdown export honours the active tab, cancellation and local edits',options,async t=>{
  const {events,origin,evaluate:read,click,shot,setViewport} = await dashboard(t,'home');
  await click('[data-tab=desktop]');
  await until(()=>read("el('tab-desktop').classList.contains('active')"),'personal dashboard');
  const save = '#btn-note-markdown';
  const text = '- [ ] Чай\n- [x] Хлеб  \n[[Рецепты]]';
  assert.ok(await read("el('btn-note-markdown').disabled"));
  await read(`fill('sticky-note-content',${JSON.stringify(text)})`);
  await until(()=>read("!el('btn-note-markdown').disabled"),'saved note ready');
  await click(save);
  await until(()=>read("el('note-export-status').textContent.includes('Покупки.md')"),'export feedback');
  assert.deepEqual(await read('qa.exports'),[['groceries',text]]);
  await click('#btn-note-tab-ideas');
  assert.equal(await read("el('note-export-status').textContent"),'');
  await read("fill('sticky-note-content','Оформить [[Проект]]');qa.exportMode='cancel'");
  await click(save);
  assert.equal(await read("el('note-export-status').textContent"),'');
  await read("qa.exportMode='error'");
  await click(save);
  assert.equal(await read("el('note-export-status').dataset.tone"),'error');
  assert.equal(await read("el('sticky-note-content').value"),'Оформить [[Проект]]');
  await read("qa.exportMode='slow'");
  await click(save);
  await click(save);
  assert.equal(await read("qa.exports.length"),4);
  assert.ok(await read("el('btn-note-markdown').disabled"));
  await click('#btn-note-tab-groceries');
  await read("qa.exportReady({ok:true,name:'Идеи.md'})");
  await until(()=>read("!el('btn-note-markdown').disabled"),'re-enable after picker');
  assert.equal(await read("el('note-export-status').textContent"),'');
  assert.equal(await read("el('sticky-note-content').value"),text);
  assert.equal(await read("JSON.parse(localStorage.getItem('astra_notes')).ideas"),'Оформить [[Проект]]');
  await read("qa.exportMode='ok'");
  await click(save);
  await read("el('btn-note-markdown').scrollIntoView({block:'center'})");
  await shot('obsidian-export');
  await setViewport(680,510,1.25);
  assert.deepEqual(await read("overflow('.note-actions,#btn-note-markdown,[data-widget=notes]')"),[]);
  assertClean(events,origin);
});

test('Narrow windows · navigation, actions, time inspector and seat preview', options, async t => {
  const { events, origin, evaluate:read, setViewport, navigate, click, shot } = await dashboard(t,'flows');
  await read(`localStorage.setItem('qa-rows',JSON.stringify(Array.from({length:16},(_,i)=>({
    phrase:'Моя команда '+(i+1),action:'say',target:'Привет!',enabled:true
  }))))`);
  await navigate('dashboard/dashboard.html?tab=flows');
  await until(() => read('el("command-list").children.length === 16'), 'long command list');
  for(const [w,h,scale] of [[804,601,1],[806,475,1.25],[642,475,1.25]]) {
    await setViewport(w,h,scale);
    assert.deepEqual(await read('overflow(".nav-tabs,.command-workspace,.command-foot,.command-filters")'),[], 'width '+w);
    assert.ok(await read(`['command-save','command-run'].every(id=>{
      const r=el(id).getBoundingClientRect();
      return r.width>0 && r.top>=0 && r.bottom<=document.querySelector('.astra-utility').getBoundingClientRect().top;
    })`), 'footer '+w);
  }
  await click('[data-tab="model"]');
  await until(() => read('!el("avatar-model").disabled'), 'preview loaded');
  await read("el('avatar-poses').scrollIntoView({block:'center'})");
  assert.equal(await read("el('avatar-poses').querySelectorAll('button:not([hidden])').length"), 8);
  assert.deepEqual(await read("overflow('#avatar-poses,#avatar-poses button')"), []);
  for(const [anchor,seat] of [['window','window'],['taskbar_sit','taskbar'],['free','']]) {
    await click(`#avatar-poses [data-anchor="${anchor}"]`);
    assert.equal(await read("el('avatar-poses').querySelector('[aria-pressed=true]').dataset.anchor"), anchor);
    await until(() => read(`document.querySelector('.model-preview').dataset.seat==='${seat}'`),'seat '+anchor);
    if(seat) assert.ok(await read(`Math.abs(document.querySelector('.preview-ledge').offsetTop -
      document.querySelector('.model-preview').clientHeight*.64)<1`), 'seat at 64% for ' + anchor);
    if (seat === 'taskbar') {
      await read(`window.dispatchEvent(new CustomEvent('astra-overlay', {detail:{
        anchor:'window',seat:'taskbar_sit',pose:'sitting',seat_lift:72/333,scale:100
      }}))`);
      const placement = await read(`(() => {
        const box = document.querySelector('.model-preview'), rect = box.getBoundingClientRect();
        const perch = getComputedStyle(box,'::before');
        const bar = box.querySelector('.preview-ledge').getBoundingClientRect();
        const top = rect.top + box.clientTop;
        const stage = box.querySelector('.model-stage').getBoundingClientRect();
        return {height:box.clientHeight,bar:bar.top-top,perch:perch.content,
                offset:stage.top-top, stage:stage.height};
      })()`);
      const {height,bar,perch,offset,stage} = placement;
      assert.ok(perch === 'none' && Math.abs(bar - height*(.64+72/333)) < 1 &&
        Math.abs(offset + .64*stage - bar) < 1, JSON.stringify(placement));
      assert.equal(await read("el('avatar-poses').querySelector('[aria-pressed=true]').dataset.anchor"), 'window');
      await shot('taskbar-model-preview');
    } else {
      assert.ok(await read("!document.querySelector('.model-preview[data-perch]')"));
    }
  }
  await navigate('dashboard/flow_editor.html?flow=flow_work_mode');
  await until(() => read('!!document.querySelector(".palette-item[data-node-key=time_range]")'), 'palette');
  await read('document.querySelector(".palette-item[data-node-key=time_range]").click()');
  for(const [w,h] of [[642,475],[806,475],[804,601]]) {
    await setViewport(w,h,1.25);
    assert.ok(await read(`['start','end'].every(key=>{
      const input=document.querySelector('[data-param-key='+key+']');
      const box=el('flow-inspector').getBoundingClientRect(), r=input.getBoundingClientRect();
      return r.width>0 && r.left>=box.left && r.right<=box.right && r.bottom<=box.bottom;
    })`), 'time range '+w);
  }
  assertClean(events,origin);
});

test('Commands · viewport, drafts, validation, save, run consent, delete, undo and reload', options, async t => {
  const { command, events, origin, evaluate: read, setViewport, navigate, shot, click, content } = await dashboard(t, 'flows');
  const count = n => until(() => read('el("command-list").children.length === ' + n), n + ' commands');
  await count(4);
  for (const [w, h, scale] of [[1080, 720, 1], [940, 620, 1], [819, 512, 1.25], [680, 600, 1], [480, 720, 1]]) {
    await setViewport(w, h, scale);
    assert.deepEqual(await read('overflow("#tab-flows, .command-workspace, .command-editor-header, .command-canvas, .command-foot, .command-item, #command-actions")'), [], 'Command layout at ' + w);
    if (w >= 819) assert.equal(await read('el("command-save").getBoundingClientRect().bottom <= document.querySelector(".astra-utility").getBoundingClientRect().top'), true, 'Save button visible at ' + w);
    if (w === 1080 || w === 819) await shot('commands-' + w);
  }
  await setViewport(1080, 720);
  await click('#command-system');
  assert.ok(await read('el("jarvis-commands").open && document.querySelectorAll(".btn-jarvis-cmd:disabled").length === 6'));
  await click('#jarvis-commands header button');
  assert.ok(await read('!el("jarvis-commands").open'));
  assert.equal(await read('el("command-target").tagName'), 'TEXTAREA');
  await click('[data-filter=off]');
  await count(1);
  await click('[data-command-index="2"]');
  assert.equal(await read('el("command-run").disabled'), true);
  await click('[data-filter=all]');
  await click('[data-command-index="0"]');
  await click('#command-copy');
  assert.ok(await read('el("command-phrase").value.endsWith("копия") && el("command-run").disabled'));
  await read('fill("command-phrase", "  ПОРА  за работу! ")');
  await click('#command-save');
  assert.match(await content('#command-phrase-error'), /используется/);
  await read('fill("command-phrase", "Вечерний отчёт"); fill("command-target", "Первая строка\\nВторая строка")');
  await click('#command-actions input[value=url]');
  await read('fill("command-target", "https://user@example.org")');
  await click('#command-save');
  assert.equal(await read('el("command-target").getAttribute("aria-invalid")'), 'true');
  assert.deepEqual(await read('qa.saves'), []);
  await click('#command-actions input[value=app]');
  await click('#command-browse');
  assert.match(await read('el("command-target").value'), /Редактор\.exe/);
  await click('#command-actions input[value=say]');
  assert.equal(await read('el("command-target").value'), 'Первая строка\nВторая строка');
  await click('[data-tab=workshop]');
  await click('#new-flow');
  assert.ok(await read('el("command-confirm").open && el("command-confirm-ok").getBoundingClientRect().width > 0'));
  await click('#command-confirm button[value=cancel]');
  await click('[data-tab=flows]');
  await read('qa.fail = true');
  await click('#command-save');
  assert.match(await content('#command-feedback'), /Нет места/);
  assert.ok(await read('el("command-run").disabled && el("command-phrase").value === "Вечерний отчёт"'));
  await read('qa.fail = false');
  await command('Input.dispatchKeyEvent', { type: 'keyDown', code: 'KeyS', key: 's', modifiers: 2 });
  await command('Input.dispatchKeyEvent', { type: 'keyUp', code: 'KeyS', key: 's', modifiers: 2 });
  await count(5);
  assert.equal(await read('el("command-run").disabled'), false, 'Saved command can be run');
  await click('#command-run');
  assert.ok(await read('el("command-confirm").open && el("command-confirm-ok").value === "ok"'));
  assert.deepEqual(await read('qa.runs'), []);
  await click('#command-confirm-ok');
  assert.deepEqual(await read('qa.runs'), ['Вечерний отчёт']);
  await read('fill("command-search", "ОТЧЕТ")');
  await count(1);
  await click('#command-delete');
  assert.equal(await read('qa.saves.length'), 1);
  await click('#command-confirm-ok');
  await count(4);
  await click('#command-undo');
  await count(5);
  await navigate('dashboard/dashboard.html?tab=flows&reload=1');
  await count(5);
  await click('[data-command-index="4"]');
  assert.equal(await read('el("command-target").value'), 'Первая строка\nВторая строка');
  await read('document.documentElement.dataset.theme="pearl"');
  await click('[data-command-index="3"]');
  await shot('commands-pearl');
  assertClean(events, origin);
});

test('Workshop · templates, lists, safe edits, recovery and import directly into editor', options, async t => {
  const { events, origin, evaluate: read, setViewport, navigate, shot, click, content } = await dashboard(t, 'workshop');
  const rows = () => read('[...el("workshop-list").querySelectorAll("strong")].map(n => n.textContent)');
  const store = 'JSON.parse(localStorage.getItem("astra_flows_v1"))';
  assert.equal(await read('el("workshop-templates").children.length'), 3);
  assert.match(await content('#workshop-empty-title'), /ваши сценарии/);
  await shot('workshop-empty');
  await read('(async () => { const { openPreset } = await import("./flow_graph.mjs"); ' +
    'const { storeFlow } = await import("./flow_store.mjs"); ' +
    'for(const [id, name] of [["scenario_morning", "Утро"], ["flow_work_mode", "Работа"], ["flow_guard", "Вечерний отчёт"]]) ' +
    'storeFlow({...openPreset(id), name}); window.dispatchEvent(new StorageEvent("storage", { key: "astra_flows_v1" })); })()');
  assert.equal((await rows()).length, 3);
  for (const [width, height, scale] of [[1080,720,1], [940,620,1], [819,512,1.25], [680,600,1], [480,720,1]]) {
    await setViewport(width, height, scale);
    assert.deepEqual(await read('overflow("#tab-workshop, .saved-flows, .scenario-card, .scenario-title, .workshop-tools, #workshop-list, #workshop-list li")'), [], 'Workshop layout at ' + width);
    if (width === 1080 || width === 819) await shot('workshop-' + width);
  }
  await setViewport(1080, 720);
  await read('el("workshop-sort").value = "size"; el("workshop-sort").dispatchEvent(new Event("change"))');
  assert.deepEqual(await rows(), ['Вечерний отчёт', 'Работа', 'Утро']);
  await read('fill("workshop-search", "отчет")');
  assert.deepEqual(await rows(), ['Вечерний отчёт']);
  await read('fill("workshop-search", "ничего")');
  assert.deepEqual(await rows(), []);
  await click('#workshop-reset');
  await click('#workshop-list [data-action=copy]');
  assert.equal((await rows()).length, 4);
  assert.match((await rows())[0], /копия/);
  await click('#workshop-list [data-action=rename]');
  await read('fill("workshop-name", "   ")');
  await click('#workshop-confirm');
  assert.ok(await read('el("workshop-dialog").open && !el("workshop-dialog-error").hidden'));
  await read('fill("workshop-name", "<img src=x onerror=alert(1)>")');
  await click('#workshop-confirm');
  assert.equal((await rows())[0], '<img src=x onerror=alert(1)>');
  assert.equal(await read('el("workshop-list").querySelector("img")'), null);
  await click('#workshop-list [data-action=delete]');
  await click('#workshop-cancel');
  assert.equal((await rows()).length, 4);
  await click('#workshop-list [data-action=delete]');
  await click('#workshop-confirm');
  assert.equal((await rows()).length, 3);
  await read('document.documentElement.dataset.theme="pearl"');
  await shot('workshop-pearl');
  await read('window.good = localStorage.getItem("astra_flows_v1"); localStorage.setItem("astra_flows_v1","{bad"); ' +
    'window.dispatchEvent(new StorageEvent("storage", { key: "astra_flows_v1" }))');
  assert.match(await content('#workshop-empty-title'), /Не удалось/);
  assert.equal(await read('localStorage.getItem("astra_flows_v1")'), '{bad');
  await read('localStorage.setItem("astra_flows_v1", good)');
  await click('#workshop-reset');
  assert.equal((await rows()).length, 3);
  await click('#workshop-import');
  await until(() => read('el("import-modal")?.open').catch(() => false), 'Import modal');
  await read('fill("import-json-textarea", JSON.stringify({name:"Новый",nodes:[{id:"q",type:"action",action:"launch_app",params:{path:"calc.exe",arguments:["x"]}}],edges:[]}))');
  await click('#btn-confirm-import');
  assert.ok(await read('!el("flow-import-error").hidden && el("import-modal").open'));
  assert.equal(await read(store + '.flows.length'), 3);
  await read('fill("import-json-textarea", JSON.stringify({name:"Новый",nodes:[{id:"q",type:"action",action:"delay",params:{milliseconds:80}}],edges:[]}))');
  await click('#btn-confirm-import');
  assert.ok(await read('!el("import-modal").open'));
  assert.equal(await read(store + '.flows.length'), 4);
  assert.deepEqual(await read('qa.flows'), []);
  await navigate('dashboard/dashboard.html?tab=workshop');
  assert.equal((await rows())[0], 'Новый');
  assertClean(events, origin);
});

test('Editor · keep typing through autosave, switch immediately and refuse a lossy switch', options, async t => {
  const { events, origin, evaluate: read, setViewport, navigate, click, content, shot } = await openEdge(t, fixture, shots);
  await setViewport(940, 620);
  await navigate('dashboard/flow_editor.html?new=1');
  await click('.palette-item[data-node-key=speak]');
  const text = 'document.querySelector("#flow-inspector [data-param-key=text]")';
  const edit = value => read(text + '.value = ' + JSON.stringify(value) + '; ' + text + '.dispatchEvent(new Event("input"))');
  const library = 'JSON.parse(localStorage.getItem("astra_flows_v1")).flows';
  await edit('Первая часть');
  await until(async () => (await content('#flow-save-state')) === 'Сохранено', 'first autosave');
  await edit('Первая часть и продолжение');
  await until(async () => (await content('#flow-save-state')) === 'Сохранено', 'second autosave');
  assert.equal(await read(library + '[0].nodes[0].params.text'), 'Первая часть и продолжение');
  await shot('editor-inspector');
  await read('fill("flow-name-input", "Смена без паузы"); el("btn-new-flow").click()');
  assert.equal(await read(library + '[0].name'), 'Смена без паузы');
  assert.equal(await read('flowEditor.getState().nodes.length'), 0);
  await read('window.originalSet = Storage.prototype.setItem; Storage.prototype.setItem = () => {throw new Error("quota")}; ' +
    'fill("flow-name-input", "Не терять"); el("btn-new-flow").click()');
  assert.equal(await read('flowEditor.getState().name'), 'Не терять');
  assert.match(await content('#flow-save-state'), /Ошибка/);
  await read('Storage.prototype.setItem = window.originalSet; el("btn-new-flow").click()');
  assert.equal(await read(library + '[1].name'), 'Не терять');
  assertClean(events, origin);
});

test('Editor · simulate locally, confirm a single run, identify failures and show notifications', options, async t => {
  const { events, origin, evaluate: read, setViewport, navigate, click, content, shot } = await openEdge(t, fixture, shots);
  await setViewport(1080, 720);
  await navigate('dashboard/flow_editor.html?flow=flow_work_mode');
  await until(() => read('window.flowEditor && !el("btn-execute-flow").disabled'), 'flow controls');
  await click('#btn-confirm-run');
  await click('#btn-run-flow');
  await click('#btn-execute-flow');
  assert.ok(await read('el("flow-run-modal").open'));
  await click('#flow-run-modal form button');
  assert.deepEqual(await read('qa.flows'), []);
  await read('pywebview.api.execute_flow = async payload => {' +
    'qa.flows.push(payload); return {success:false, error:"Проверка отказа", executed_nodes:["start","running","greeting"],' +
    'failed_node:"greeting",failed_nodes:["greeting"],notifications:[{title:"Проверка",message:"<b>текст</b>"}]}; }');
  await click('#btn-execute-flow');
  await click('#btn-confirm-run');
  await until(() => read('qa.flows.length === 1 && !el("btn-execute-flow").disabled'), 'completed mocked flow');
  assert.equal(await read('document.querySelector(".flow-node[data-failed=true]")?.dataset.nodeId'), 'greeting');
  assert.equal(await read('document.querySelector(".flow-node[data-failed=true]")?.dataset.visited'), 'false');
  assert.match(await content('#console-logs-container'), /Проверка отказа/);
  assert.match(await content('#console-logs-container'), /<b>текст<\/b>/);
  assert.equal(await read('document.querySelector("#console-logs-container b")'), null);
  await shot('editor-failed');
  await click('#btn-run-flow');
  assert.equal(await read('document.querySelector(".flow-node[data-failed=true]")'), null);
  assert.equal(await read('qa.flows.length'), 1);
  assertClean(events, origin);
});

test('Window drag regions · moving the morning briefing node and canvas', options, async t => {
  const { command, evaluate: read, navigate, events, origin, click } = await dashboard(t, 'workshop');
  const point = (selector, x = 0.5, y = 0.5) => read(`(() => {
    const box = document.querySelector('${selector}').getBoundingClientRect();
    return {x: box.left + box.width * ${x}, y: box.top + box.height * ${y}};
  })()`);
  const movesWindow = ({x,y}) => read(`document.elementFromPoint(${x},${y}).matches('.pywebview-drag-region')`);
  const drag = async (start, dx, dy) => {
    assert.equal(await movesWindow(start), false);
    const end = {x: start.x + dx, y: start.y + dy};
    const mouse = (type, position, buttons) => command('Input.dispatchMouseEvent',
      {type, ...position, button: 'left', buttons, clickCount: 1});
    await mouse('mousePressed', start, 1);
    if (dx || dy) await mouse('mouseMoved', end, 1);
    await mouse('mouseReleased', end, 0);
  };
  assert.ok(await movesWindow(await point('.titlebar-brand')));
  assert.equal(await movesWindow(await point('.nav-tab-btn')), false);
  assert.equal(await movesWindow(await point('#btn-win-close')), false);
  assert.equal(await movesWindow(await point('.main-viewport')), false);

  await navigate('dashboard/flow_editor.html?flow=scenario_morning');
  const node = '.flow-node[data-node-id=greeting]';
  await until(() => read(`!!document.querySelector('${node}') && window.flowEditor != null`), 'morning briefing');
  assert.ok(await movesWindow(await point('.flow-top-toolbar', 0.5, 0.08)));
  for (const selector of ['.flow-back', '#flow-name-input', '#btn-run-flow']) {
    assert.equal(await movesWindow(await point(selector)), false, selector);
  }
  const positions = () => read('flowEditor.getState().nodes.map(n => n.position)');
  const original = await positions();
  for (const handle of ['.node-summary', '.node-title']) {
    const start = await point(node + ' ' + handle);
    await drag(start, 72, -28);
    const end = await point(node + ' ' + handle);
    assert.ok(Math.abs(end.x - start.x - 72) < 1 && Math.abs(end.y - start.y + 28) < 1);
    assert.ok(await read('el("flow-inspector").hidden'));
    assert.deepEqual((await positions()).slice(0, 2), original.slice(0, 2));
    await click('#btn-flow-undo');
    assert.deepEqual(await positions(), original);
  }
  const before = await point(node);
  await drag(await point('#canvas-viewport', 0.1, 0.5), 33, -16);
  const after = await point(node);
  assert.ok(Math.abs(after.x - before.x - 33) < 1 && Math.abs(after.y - before.y + 16) < 1);
  assert.deepEqual(await positions(), original);
  await drag(await point(node + ' .node-summary'), 0, 0);
  assert.ok(await read('!el("flow-inspector").hidden'));
  assertClean(events, origin);
});

test('Editor · responsive controls and fit', options, async t => {
  const { events, origin, evaluate: read, setViewport, navigate, click, shot } = await openEdge(t, fixture, shots);
  await setViewport(1080, 720);
  await navigate('dashboard/flow_editor.html?flow=flow_work_mode');
  const overflow = {};
  for (const [w, h, scale] of [[1080,720,1], [940,620,1], [819,512,1.25], [680,600,1], [480,720,1]]) {
    await setViewport(w, h, scale);
    const inBounds = '(() => {const v=el("canvas-viewport").getBoundingClientRect(); return [...document.querySelectorAll(".flow-node")].every(node=>{const b=node.getBoundingClientRect();return b.left>=v.left && b.top>=v.top && b.bottom<=v.bottom && b.right<=v.right})})()';
    // The media query change can arrive after the viewport resize and initial fit.
    await until(async () => (await read('el("flow-library").hidden')) === (w <= 680), 'Library at ' + w, 2500);
    await until(() => read(inBounds), 'Automatic fit at ' + w, 2500);
    assert.ok(await read('el("flow-simulation-branch").clientWidth > 100'));
    if (w !== 940) await shot('editor-' + w);
    const bad = await read('overflow(".flow-top-toolbar, .flow-header-actions, .flow-name, .flow-canvas-tools, .flow-canvas-actions, .flow-zoom, .flow-console-header, .flow-identity, .flow-sidebar-top, .flow-segments")');
    if (bad.length) overflow[w] = bad;
  }
  assert.deepEqual(overflow, {});
  await click('#btn-toggle-library');
  await click('.palette-item[data-node-key=speak]');
  assert.equal(await read('el("flow-library").hidden && !el("flow-inspector").hidden'), true);
  await click('#btn-zoom-in');
  const zoom = await read('el("zoom-level-text").textContent');
  await click('#btn-close-inspector');
  await setViewport(1080, 720);
  assert.equal(await read('el("zoom-level-text").textContent'), zoom, 'Manual zoom is retained');
  await click('#btn-center-view');
  for (const key of ['notification', 'launch_app', 'delay']) await click('.palette-item[data-node-key=' + key + ']');
  assert.ok(await read('(() => {const nodes=flowEditor.getState().nodes; return nodes.every((node,i)=>nodes.slice(i+1).every(next=>Math.abs(node.position.x-next.position.x)>=208 || Math.abs(node.position.y-next.position.y)>=96))})()'));
  assertClean(events, origin);
});
