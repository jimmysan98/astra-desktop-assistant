import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { edge, until, openEdge } from './dashboard_edge.mjs';

const rootDir = fileURLToPath(new URL('../', import.meta.url));
const shotsDir = process.env.ASTRA_TEST_SHOTS_DIR || join(rootDir, 'COORDINATION', 'qa-neon3-s14');

const VIEWPORTS = [
  [900, 600],
  [940, 620],
  [1080, 720],
  [1440, 900],
];

function installFixture() {
  const fixture = window.fixture = {
    sockets: [],
    executedFlows: [],
    avatarCalls: [],
    anchorCalls: [],
    running: false,
    config: 0,
    avatarKind: '3d',
  };
  const mockProfile = {
    name: 'Михаил',
    city: 'Москва',
    persona: '',
    provider: 'deepseek',
    model: 'deepseek-chat',
    volume: 90,
    microphone: 'Fifine USB Microphone',
    wake_name: 'Астра',
    wake_only: false,
    memory: true,
    web: false,
    auto_city: false,
    offline: false,
    native: false,
    keys: {},
    mcp_url: '',
    mcp_tools: '',
    folder: '',
  };

  window.WebSocket = class extends EventTarget {
    static OPEN = 1;
    constructor() {
      super();
      this.sent = [];
      fixture.sockets.push(this);
    }
    open() {
      this.readyState = 1;
      this.dispatchEvent(new Event('open'));
    }
    send(text) { this.sent.push(JSON.parse(text)); }
    close() {
      this.readyState = 3;
      this.dispatchEvent(new Event('close'));
    }
    receive(data) {
      const payload = data instanceof ArrayBuffer ? data : JSON.stringify({ v: 1, ...data });
      this.dispatchEvent(new MessageEvent('message', { data: payload }));
    }
  };

  window.pywebview = { api: {} };
  document.addEventListener('DOMContentLoaded', () => setTimeout(() => {
    window.pywebview.api = {
      get_ws_config: async () => ({ url: 'ws://127.0.0.1:23001/v1', token: `s14-${++fixture.config}` }),
      get_profile: async () => mockProfile,
      get_microphones: async () => ['Fifine USB Microphone', 'Steam Streaming Microphone'],
      get_audio_input_state: async () => ({
        devices: ['Fifine USB Microphone', 'Steam Streaming Microphone'],
        default: 'Fifine USB Microphone',
        selected: mockProfile.microphone,
        active: mockProfile.microphone,
        running: fixture.running,
        available: true,
        native: false,
        error: '',
      }),
      get_settings: async () => ({
        theme: localStorage.getItem('astra_saved_theme') || 'obsidian',
        mode: 'chat',
        voice: 'xenia',
      }),
      save_settings: async (s) => {
        localStorage.setItem('astra_saved_theme', s.theme);
        return s;
      },
      get_offline_stt_state: async () => ({ available: true, running: fixture.running, error: '' }),
      toggle_offline_stt: async (enabled) => {
        fixture.running = Boolean(enabled);
        return true;
      },
      get_commands: async () => [
        { phrase: 'Доброе утро', action: 'say', target: 'Привет!', enabled: true },
      ],
      save_commands: async () => ({ ok: true }),
      get_click_through: async () => false,
      toggle_click_through: async (v) => Boolean(v),
      get_avatar: async () => ({ kind: fixture.avatarKind, custom: false }),
      set_avatar: async (kind) => {
        fixture.avatarCalls.push(kind);
        fixture.avatarKind = kind;
        return { kind, custom: false };
      },
      avatar_gesture: async () => {},
      get_overlay_state: async () => ({ anchor: 'free', pose: 'standing', hotkey: 'Alt+Z', visible: true }),
      set_avatar_anchor: async (anchor, feet) => {
        fixture.anchorCalls.push({ anchor, feet });
        return { anchor, pose: anchor === 'window' ? 'sitting' : 'standing', hotkey: 'Alt+Z', visible: true };
      },
      execute_flow: async (payload) => {
        fixture.executedFlows.push(payload);
        return {
          success: true,
          executed_nodes: (payload?.nodes || []).map((n) => n.id),
          log: ['Executing flow in mock bridge', `Nodes: ${(payload?.nodes || []).length}`],
        };
      },
    };
    window.dispatchEvent(new Event('pywebviewready'));
  }, 0));
}

test('S1.4 Flow Editor, Dashboard layout, mic.level, 2.5D/VRM & XSS defense in isolated Edge', { skip: !existsSync(edge), timeout: 90000 }, async (t) => {
  const { command, events, origin, evaluate, setViewport, navigate, shot, click, content } = await openEdge(t, installFixture, shotsDir);

  async function assertZeroInfiniteAnimations() {
    const count = await evaluate(`document.getAnimations().filter(a => a.playState === 'running' && a.effect?.getTiming?.().iterations === Infinity).length`);
    assert.equal(count, 0, 'Expected 0 infinite running CSS animations');
  }

  // =========================================================================
  // PART 1: Dashboard checks at 900x600, 940x620, 1080x720, 1440x900
  // =========================================================================
  await setViewport(900, 600);
  await navigate('dashboard/dashboard.html');
  await until(() => evaluate('fixture.sockets.length > 0'), 'dashboard ws');
  await evaluate('fixture.sockets.at(-1).open(); fixture.sockets.at(-1).receive({ type: "ready" })');
  await until(() => evaluate('document.querySelector("#pf-microphone") !== null'), 'preferences mounted');

  // Verify hero heading fix: #home-identity is large heading, .home-spark is small cyan accent
  const heroMetrics = await evaluate(`(() => {
    const h1 = document.querySelector('.home-hero h1');
    const id = document.querySelector('#home-identity');
    const spark = document.querySelector('.home-hero .home-spark');
    return {
      h1Size: parseFloat(getComputedStyle(h1).fontSize),
      idSize: parseFloat(getComputedStyle(id).fontSize),
      sparkSize: parseFloat(getComputedStyle(spark).fontSize),
      idText: id.textContent.trim(),
    };
  })()`);
  assert.equal(heroMetrics.idText, 'твоя Астра');
  assert.ok(heroMetrics.idSize >= 44, `#home-identity must render as large hero title, got ${heroMetrics.idSize}px`);
  assert.ok(Math.abs(heroMetrics.idSize - heroMetrics.h1Size) < 1, '#home-identity fontSize must match h1');
  assert.ok(heroMetrics.sparkSize < heroMetrics.idSize * 0.5, '.home-spark should stay compact accent');

  // Verify WS mic.state + mic.level {"v":1,"type":"mic.level","level":0.3,"speech":true}
  await evaluate(`fixture.sockets.at(-1).receive({ type: 'mic.state', running: true, message: 'Слушаю' })`);
  await evaluate(`fixture.sockets.at(-1).receive({ type: 'mic.level', level: 0.3, speech: true })`);
  await until(async () => (await content('#chat-mic-label')) === 'Слышу вас', 'chat mic.level speech=true');
  const micState = await evaluate(`(() => {
    const r = document.querySelector('#chat-mic-readout');
    return {
      visible: !r.hidden,
      speech: r.dataset.speech,
      level: r.style.getPropertyValue('--mic-level'),
      pfMicValue: document.querySelector('#pf-microphone')?.value,
      pfMicCount: document.querySelectorAll('#pf-microphone option').length,
    };
  })()`);
  assert.equal(micState.visible, true);
  assert.equal(micState.speech, 'true');
  assert.ok(Number(micState.level) > 0.25 && Number(micState.level) < 0.4);
  assert.equal(micState.pfMicValue, 'Fifine USB Microphone');
  assert.ok(micState.pfMicCount >= 3);
  await shot('dashboard-home-900x600');

  // Check zero horizontal overflow & zero infinite animations across all 4 viewports & key tabs
  for (const [w, h] of VIEWPORTS) {
    await setViewport(w, h);
    for (const tab of ['home', 'desktop', 'flows', 'workshop', 'model', 'ai', 'settings']) {
      await click(`[data-tab="${tab}"]`);
      const overflow = await evaluate('document.documentElement.scrollWidth > window.innerWidth || document.querySelector(".main-viewport").scrollWidth > window.innerWidth');
      assert.equal(overflow, false, `Dashboard overflow on tab=${tab} at ${w}x${h}`);
    }
    await assertZeroInfiniteAnimations();
    if (w === 940) {
      await click('[data-tab="settings"]');
      await shot('dashboard-settings-940x620');
    }
    if (w === 1080) {
      await click('[data-tab="workshop"]');
      await shot('dashboard-workshop-1080x720');
    }
    if (w === 1440) {
      await click('[data-tab="model"]');
      await until(() => evaluate('!document.querySelector("#avatar-kind").disabled'), 'avatar-kind enabled');
      // Switch to 2.5D mode in preview & test anchor selector
      await evaluate(`{ const sel = document.querySelector('#avatar-kind'); sel.value = '2.5d'; sel.dispatchEvent(new Event('change')); }`);
      await until(async () => (await content('#model-preview-status')).includes('2.5D'), '2.5D preview status');
      await evaluate(`{ const anc = document.querySelector('#avatar-anchor'); anc.value = 'window'; anc.dispatchEvent(new Event('change')); }`);
      await until(() => evaluate('fixture.anchorCalls.length > 0'), 'anchor rpc');
      assert.equal(await evaluate('fixture.anchorCalls.at(-1).anchor'), 'window');
      await shot('dashboard-model-1440x900');
    }
  }

  // =========================================================================
  // PART 2: Flow Editor from Workshop (?new=1), nodes, edges, time_range overnight
  // =========================================================================
  await setViewport(1080, 720);
  await click('[data-tab="workshop"]');
  const newHref = await evaluate('document.querySelector("#new-flow").getAttribute("href")');
  assert.equal(newHref, 'flow_editor.html?new=1');
  await navigate(`dashboard/${newHref}`);
  await until(() => evaluate('document.querySelectorAll("#flow-node-library .palette-item").length >= 14'), 'node library populated');
  await assertZeroInfiniteAnimations();

  // Search nodes
  await evaluate(`{ const s = document.querySelector('#flow-node-search'); s.value = 'период'; s.dispatchEvent(new Event('input')); }`);
  assert.equal(await evaluate('document.querySelectorAll("#flow-node-library .palette-item").length'), 1);
  await evaluate(`{ const s = document.querySelector('#flow-node-search'); s.value = ''; s.dispatchEvent(new Event('input')); }`);

  // Name the scenario & add trigger + time_range + speak (true) + notification (false)
  await evaluate(`{ const inp = document.querySelector('#flow-name-input'); inp.value = 'Ночной режим'; inp.dispatchEvent(new Event('input')); }`);
  await click('.palette-item[data-node-key="voice_command"]');
  await click('.palette-item[data-node-key="time_range"]');
  await click('.palette-item[data-node-key="speak"]');
  await click('.palette-item[data-node-key="notification"]');
  assert.equal(await evaluate('document.querySelectorAll("#nodes-layer .flow-node").length'), 4);

  const ids = await evaluate('window.flowEditor.getState().nodes.map(n => n.id)');
  const [trigId, timeId, speakId, notifId] = ids;

  // Configure time_range overnight 22:00 -> 06:00 via inspector
  await click(`.flow-node[data-node-id="${timeId}"] .node-select`);
  await until(() => evaluate('!document.querySelector("#flow-inspector").hidden'), 'inspector visible');
  await evaluate(`(() => {
    const start = document.querySelector('#flow-inspector [data-param-key="start"]');
    const end = document.querySelector('#flow-inspector [data-param-key="end"]');
    start.value = '22:00'; start.dispatchEvent(new Event('input'));
    end.value = '06:00'; end.dispatchEvent(new Event('input'));
  })()`);

  // Connect nodes via click-to-connect ports (trigger -> time_range, true -> speak, false -> notification)
  await click(`.flow-node[data-node-id="${trigId}"] .port-output`);
  await click(`.flow-node[data-node-id="${timeId}"] .port-input`);
  await click(`.flow-node[data-node-id="${timeId}"] .port-output-true`);
  await click(`.flow-node[data-node-id="${speakId}"] .port-input`);
  await click(`.flow-node[data-node-id="${timeId}"] .port-output-false`);
  await click(`.flow-node[data-node-id="${notifId}"] .port-input`);
  assert.equal(await evaluate('document.querySelectorAll("#edges-group .flow-edge").length'), 3);

  // Auto-layout + fit + explicit save
  await click('#btn-auto-layout');
  await evaluate('document.querySelector("#flow-more").open = true');
  await click('#btn-save-flow');
  assert.equal(await content('#flow-save-state'), 'Сохранено');

  // Local simulation across midnight (must NOT invoke pywebview.api.execute_flow!)
  const simNight = await evaluate('window.flowEditor.simulateAt(new Date(2026, 11, 14, 23, 30))');
  assert.equal(simNight.ok, true);
  assert.deepEqual(simNight.steps.map((s) => s.id), [trigId, timeId, speakId]);
  assert.equal(await evaluate('fixture.executedFlows.length'), 0, 'Simulation must never call api.execute_flow');

  const simDay = await evaluate('window.flowEditor.simulateAt(new Date(2026, 11, 14, 12, 0))');
  assert.equal(simDay.ok, true);
  assert.deepEqual(simDay.steps.map((s) => s.id), [trigId, timeId, notifId]);
  assert.equal(await evaluate('fixture.executedFlows.length'), 0);

  // Also verify UI Simulation button with branch override = "true"
  await evaluate(`{ const b = document.querySelector('#flow-simulation-branch'); b.value = 'true'; }`);
  await click('#btn-run-flow');
  assert.equal(await evaluate('document.querySelector(`.flow-node[data-node-id="${' + JSON.stringify(speakId) + '}"]`).dataset.visited'), 'true');
  assert.equal(await evaluate('fixture.executedFlows.length'), 0);

  // Verify invalid launch_app target with shell metacharacters blocks real execution
  await click('.palette-item[data-node-key="launch_app"]');
  const badAppId = await evaluate('window.flowEditor.getState().nodes.at(-1).id');
  await evaluate(`{ const p = document.querySelector('#flow-inspector [data-param-key="path"]'); p.value = 'notepad.exe & calc.exe'; p.dispatchEvent(new Event('input')); }`);
  assert.equal(await evaluate('document.querySelector("#btn-execute-flow").disabled'), true, 'Invalid launch_app path must disable Execute');
  await click(`.flow-node[data-node-id="${badAppId}"] .node-delete-btn`);

  // Real execution requires confirmation via #flow-run-modal
  await until(() => evaluate('!document.querySelector("#btn-execute-flow").disabled'), 'execute enabled');
  await click('#btn-execute-flow');
  assert.equal(await evaluate('document.querySelector("#flow-run-modal").open'), true);
  assert.ok(await evaluate('document.querySelectorAll("#flow-run-effects li").length >= 2'));
  assert.equal(await evaluate('fixture.executedFlows.length'), 0, 'Must wait for modal confirmation');

  // Confirm execution -> calls api.execute_flow({id, name, nodes, edges}) without shell args
  await click('#btn-confirm-run');
  await until(() => evaluate('fixture.executedFlows.length === 1'), 'execute_flow called');
  const sentFlow = await evaluate('fixture.executedFlows[0]');
  assert.equal(sentFlow.nodes.length, 4);
  assert.equal(sentFlow.edges.length, 3);
  assert.equal(sentFlow.nodes.some((n) => 'arguments' in (n.params || {})), false);

  // Undo / Redo check
  await click('.palette-item[data-node-key="delay"]');
  assert.equal(await evaluate('document.querySelectorAll("#nodes-layer .flow-node").length'), 5);
  await click('#btn-flow-undo');
  assert.equal(await evaluate('document.querySelectorAll("#nodes-layer .flow-node").length'), 4);
  await click('#btn-flow-redo');
  assert.equal(await evaluate('document.querySelectorAll("#nodes-layer .flow-node").length'), 5);
  await click('#btn-flow-undo');
  await evaluate('window.flowEditor.saveNow()');

  // Verify saved flow appears in Workshop & round-trips back via ?flow=<id>
  const savedFlowId = await evaluate('window.flowEditor.getState().id');
  await navigate('dashboard/dashboard.html?tab=workshop');
  await until(() => evaluate('document.querySelectorAll("#workshop-list li").length >= 1'), 'saved flow in workshop');
  const workshopLink = await evaluate('document.querySelector("#workshop-list a").getAttribute("href")');
  assert.equal(workshopLink, `flow_editor.html?flow=${encodeURIComponent(savedFlowId)}`);
  await navigate(`dashboard/${workshopLink}`);
  assert.equal(await evaluate('document.querySelector("#flow-name-input").value'), 'Ночной режим');
  assert.equal(await evaluate('document.querySelectorAll("#nodes-layer .flow-node").length'), 4);

  // Screenshots & overflow check across all 4 resolutions (dark + pearl light theme)
  for (const [w, h] of VIEWPORTS) {
    await setViewport(w, h);
    await click('#btn-center-view');
    if (w === 1440) {
      await evaluate(`localStorage.setItem('astra_saved_theme', 'pearl'); window.dispatchEvent(new StorageEvent('storage', { key: 'astra_saved_theme', newValue: 'pearl' }));`);
      assert.equal(await evaluate('document.documentElement.dataset.theme'), 'pearl');
    }
    const overflow = await evaluate('document.documentElement.scrollWidth > window.innerWidth');
    assert.equal(overflow, false, `Flow Editor horizontal overflow at ${w}x${h}`);
    await assertZeroInfiniteAnimations();
    await shot(w === 1440 ? `flow-editor-pearl-${w}x${h}` : `flow-editor-dark-${w}x${h}`);
  }
  await evaluate(`localStorage.setItem('astra_saved_theme', 'obsidian'); window.dispatchEvent(new StorageEvent('storage', { key: 'astra_saved_theme', newValue: 'obsidian' }));`);

  // =========================================================================
  // PART 3: XSS Defense on JSON import & launch_app shell-arg rejection
  // =========================================================================
  const xssPayload = JSON.stringify({
    name: '<img src=x onerror="window.__xss=1">',
    nodes: [
      { id: 't1', type: 'trigger', action: 'on_hotkey', title: '<svg onload="window.__xss=2">', params: { shortcut: '<script>window.__xss=3</script>' }, position: { x: 0, y: 0 } },
      { id: 'a1', type: 'action', action: 'speak', title: '<b>Safe</b>', params: { text: '<img src=x onerror="window.__xss=4">' }, position: { x: 0, y: 150 } },
    ],
    edges: [{ from: 't1', to: 'a1', handle: 'default' }],
  });
  await click('#btn-open-import');
  assert.equal(await evaluate('document.querySelector("#import-modal").open'), true);
  await evaluate(`document.querySelector('#import-json-textarea').value = ${JSON.stringify(xssPayload)}`);
  await click('#btn-confirm-import');
  await until(() => evaluate('!document.querySelector("#import-modal").open'), 'import closed');
  const xssCheck = await evaluate(`({
    xssGlobal: window.__xss,
    imgCount: document.querySelectorAll('#nodes-layer img, #flow-inspector img, #toast-container img, #console-logs-container img').length,
    scriptCount: document.querySelectorAll('#nodes-layer script').length,
    nameValue: document.querySelector('#flow-name-input').value,
    nodeTitle: document.querySelector('.flow-node[data-node-id="t1"] .node-title').textContent,
  })`);
  assert.equal(xssCheck.xssGlobal, undefined);
  assert.equal(xssCheck.imgCount, 0);
  assert.equal(xssCheck.scriptCount, 0);
  assert.equal(xssCheck.nameValue, '<img src=x onerror="window.__xss=1">');
  assert.equal(xssCheck.nodeTitle, '<svg onload="window.__xss=2">');

  // Shell arguments in launch_app must be rejected on import
  const badShellPayload = JSON.stringify({
    name: 'BadShell',
    nodes: [{ id: 'a1', type: 'action', action: 'launch_app', params: { path: 'notepad.exe', arguments: ['/c', 'calc'] }, position: { x: 0, y: 0 } }],
    edges: [],
  });
  await click('#btn-open-import');
  await evaluate(`document.querySelector('#import-json-textarea').value = ${JSON.stringify(badShellPayload)}`);
  await click('#btn-confirm-import');
  assert.equal(await evaluate('document.querySelector("#import-modal").open'), true);
  assert.equal(await evaluate('document.querySelector("#flow-import-error").hidden'), false);
  await click('#btn-cancel-import');

  // Delete flow via #flow-delete-modal
  await evaluate('document.querySelector("#flow-more").open = true');
  await click('#btn-delete-flow');
  assert.equal(await evaluate('document.querySelector("#flow-delete-modal").open'), true);
  await click('#btn-confirm-delete-flow');
  assert.equal(await evaluate('document.querySelector("#flow-delete-modal").open'), false);

  // =========================================================================
  // PART 4: Avatar Overlay 2.5D, sitting pose, Alt+Shift+Z hotkey hint & 32-byte lipsync
  // =========================================================================
  await setViewport(420, 600);
  await navigate('avatar/avatar.html');
  await until(() => evaluate('fixture.sockets.length > 0'), 'avatar ws');
  await evaluate('fixture.sockets.at(-1).open(); fixture.sockets.at(-1).receive({ type: "ready" })');
  await until(() => evaluate('window.avatar?.isReady()'), 'avatar ready');
  await assertZeroInfiniteAnimations();

  await evaluate(`fixture.sockets.at(-1).receive({ type: 'avatar.cue', kind: '2.5d' })`);
  await until(() => evaluate('window.avatar?.isReady() && window.avatar.getViewer()?.kind === "2.5d"'), '2.5d switched');
  await evaluate(`fixture.sockets.at(-1).receive({ type: 'avatar.overlay', anchor: 'window', pose: 'sitting', hotkey: 'Alt+Shift+Z' })`);
  assert.equal(await evaluate('window.avatar.getPose()'), 'sitting');
  assert.ok((await content('#status-label')).includes('Alt+Shift+Z'));
  const sendViseme = () => evaluate(`(() => {
    const buf = new ArrayBuffer(32);
    const dv = new DataView(buf);
    dv.setUint8(0, 1); dv.setUint8(1, 1); dv.setUint16(2, 1, true); dv.setUint32(4, ++window.__vseq || (window.__vseq = 1), true);
    [0.9, 0.85, 0.2, 0.1, 0.3, 0.4].forEach((v, i) => dv.setFloat32(8 + i * 4, v, true));
    fixture.sockets.at(-1).receive(buf);
  })()`);
  await sendViseme();
  await until(async () => {
    await sendViseme();
    return await evaluate('window.avatar.getLipsyncWeights().aa > 0.2');
  }, '2.5d lipsync aa');
  const exceptions = events.filter((e) => e.method === 'Runtime.exceptionThrown');
  assert.deepEqual(exceptions.map((e) => e.params.exceptionDetails?.text), [], 'Zero uncaught browser exceptions');
  await shot('avatar-25d-sitting');

  // Verify ZERO external network requests across the entire session
  const remote = events.filter(({ method, params }) =>
    method === 'Network.requestWillBeSent'
    && /^https?:/.test(params.request.url)
    && !params.request.url.startsWith(`${origin}/`));
  assert.deepEqual(remote.map(({ params }) => params.request.url), []);
});
