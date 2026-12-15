import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { mkdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { setTimeout as wait } from 'node:timers/promises';
import { edge, openEdge, until } from './dashboard_edge.mjs';

const SHOTS_DIR = process.env.ASTRA_TEST_SHOTS_DIR || '';
const HAS_WHITE_VRM = existsSync('ui/avatar/assets/models/White_Haired_Girl.vrm');

const MODELS = [
  { kind: '2d', model: 'astra-vector', custom: false },
  { kind: '2.5d', model: 'astra-portrait', custom: false },
  { kind: '2.5d', model: 'kujira', custom: false },
  { kind: '3d', model: 'astra-vrm', custom: false },
  ...(HAS_WHITE_VRM ? [{ kind: '3d', model: 'white-haired-girl', custom: true }] : []),
];

const EMOTIONS = ['happy', 'sad', 'angry', 'surprised', 'neutral'];

function expectedDomFor(entry) {
  if (entry.kind === '3d') return { canvases: 1, svgs: 1, outfits: 0, kujiraCanvases: 0 };
  if (entry.kind === '2d') return { canvases: 2, svgs: 2, outfits: 1, kujiraCanvases: 0 };
  if (entry.model === 'kujira') return { canvases: 2, svgs: 1, outfits: 0, kujiraCanvases: 1 };
  return { canvases: 3, svgs: 1, outfits: 1, kujiraCanvases: 0 };
}

function expectedPreviewDomFor(entry) {
  if (entry.kind === '3d') return { canvases: 1, svgs: 0, outfits: 0, kujiraCanvases: 0 };
  if (entry.kind === '2d') return { canvases: 2, svgs: 1, outfits: 1, kujiraCanvases: 0 };
  if (entry.model === 'kujira') return { canvases: 2, svgs: 0, outfits: 0, kujiraCanvases: 1 };
  return { canvases: 3, svgs: 0, outfits: 1, kujiraCanvases: 0 };
}

function percentile(values, p) {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return Number(sorted[idx].toFixed(2));
}

function summarizeTimings(values) {
  if (!values.length) return { count: 0, min: 0, p50: 0, p95: 0, max: 0, avg: 0 };
  const sum = values.reduce((a, b) => a + b, 0);
  return {
    count: values.length,
    min: Number(Math.min(...values).toFixed(2)),
    p50: percentile(values, 50),
    p95: percentile(values, 95),
    max: Number(Math.max(...values).toFixed(2)),
    avg: Number((sum / values.length).toFixed(2)),
  };
}

function metricsMap(metrics) {
  return Object.fromEntries(metrics.map(({ name, value }) => [name, value]));
}

async function collectGcSnapshot(command, evaluate, label) {
  for (let i = 0; i < 2; i++) {
    await command('HeapProfiler.collectGarbage');
    await wait(160);
  }
  const { metrics } = await command('Performance.getMetrics');
  const map = metricsMap(metrics);
  const dom = await evaluate(`(() => {
    const v = window.avatar?.getViewer?.();
    const info = v?.renderer?.info;
    return {
      kind: v?.kind || null,
      model: v?.model || null,
      isReady: Boolean(window.avatar?.isReady?.()),
      canvases: document.querySelectorAll('canvas').length,
      svgs: document.querySelectorAll('svg').length,
      outfits: document.querySelectorAll('.avatar-outfit').length,
      kujiraCanvases: document.querySelectorAll('canvas.kujira').length,
      webglMemory: info?.memory ? { geometries: info.memory.geometries, textures: info.memory.textures } : null,
      webglPrograms: Array.isArray(info?.programs) ? info.programs.length : null,
      contextsCreated: { ...window.__qa.contextsCreated },
      contextLostTotal: window.__qa.contextLost.length,
      contextLostMainCanvas: window.__qa.contextLost.filter(e => e.isMainCanvas).length,
      contextLostConnected: window.__qa.contextLost.filter(e => e.connected).length,
    };
  })()`);
  return {
    label,
    jsHeapUsedBytes: map.JSHeapUsedSize ?? null,
    jsHeapUsedMB: map.JSHeapUsedSize != null ? Number((map.JSHeapUsedSize / (1024 * 1024)).toFixed(3)) : null,
    jsHeapTotalMB: map.JSHeapTotalSize != null ? Number((map.JSHeapTotalSize / (1024 * 1024)).toFixed(3)) : null,
    nodes: map.Nodes ?? null,
    jsEventListeners: map.JSEventListeners ?? null,
    documents: map.Documents ?? null,
    ...dom,
  };
}

function overlayFixture() {
  const qa = window.__qa = {
    sockets: [],
    calls: [],
    docHidden: false,
    pageErrors: [],
    consoleErrors: [],
    phase: 'boot',
    drawCount: 0,
    renderCount: 0,
    switchExecutions: [],
    contextsCreated: { '2d': 0, webgl: 0, webgl2: 0, other: 0 },
    contextLost: [],
    contextRestored: [],
    currentAvatar: { kind: '2d', model: 'astra-vector', custom: false },
    overlayState: { anchor: 'free', pose: 'standing', visible: true, direction: -1, hotkey: 'Alt+Z' },
    visemeSeq: 0,
  };

  Object.defineProperty(document, 'hidden', { configurable: true, get: () => qa.docHidden });

  window.addEventListener('error', (event) => {
    qa.pageErrors.push({
      type: 'error',
      phase: qa.phase,
      message: event.message || String(event.error || 'unknown'),
    });
  });
  window.addEventListener('unhandledrejection', (event) => {
    qa.pageErrors.push({
      type: 'unhandledrejection',
      phase: qa.phase,
      message: event.reason?.message || String(event.reason || 'unknown'),
    });
  });

  const origConsoleError = console.error.bind(console);
  console.error = (...args) => {
    qa.consoleErrors.push({
      phase: qa.phase,
      text: args.map((a) => (a instanceof Error ? a.message : String(a))).join(' '),
    });
    return origConsoleError(...args);
  };

  const origGetContext = HTMLCanvasElement.prototype.getContext;
  const hookedCanvases = new WeakSet();
  HTMLCanvasElement.prototype.getContext = function patchedGetContext(type, ...rest) {
    const ctx = origGetContext.call(this, type, ...rest);
    if (ctx) {
      const bucket = type === '2d' || type === 'webgl' || type === 'webgl2' ? type : 'other';
      qa.contextsCreated[bucket] += 1;
      if ((type === 'webgl' || type === 'webgl2') && !hookedCanvases.has(this)) {
        hookedCanvases.add(this);
        const canvasEl = this;
        canvasEl.addEventListener('webglcontextlost', () => {
          qa.contextLost.push({
            phase: qa.phase,
            canvasId: canvasEl.id || '',
            ariaLabel: canvasEl.getAttribute('aria-label') || '',
            isMainCanvas: canvasEl.id === 'avatar-canvas' || canvasEl.id === 'model-preview-canvas',
            connected: canvasEl.isConnected,
            time: Math.round(performance.now()),
          });
        });
        canvasEl.addEventListener('webglcontextrestored', () => {
          qa.contextRestored.push({
            phase: qa.phase,
            canvasId: canvasEl.id || '',
            connected: canvasEl.isConnected,
            time: Math.round(performance.now()),
          });
        });
      }
    }
    return ctx;
  };

  window.WebSocket = class MockWebSocket extends EventTarget {
    static OPEN = 1;
    constructor(url) {
      super();
      this.url = url;
      this.readyState = 0;
      this.binaryType = 'blob';
      this.sent = [];
      qa.sockets.push(this);
    }
    open() {
      this.readyState = 1;
      this.dispatchEvent(new Event('open'));
    }
    send(text) {
      this.sent.push(JSON.parse(text));
    }
    close() {
      this.readyState = 3;
      this.dispatchEvent(new Event('close'));
    }
    receive(data) {
      const payload = data instanceof ArrayBuffer ? data : JSON.stringify({ v: 1, ...data });
      this.dispatchEvent(new MessageEvent('message', { data: payload }));
    }
  };

  window.__qaSendViseme = (aa = 0.72, rms = 0.65) => {
    const sock = qa.sockets.at(-1);
    if (!sock) return false;
    const buf = new ArrayBuffer(32);
    const view = new DataView(buf);
    view.setUint8(0, 1);
    view.setUint8(1, 1);
    view.setUint16(2, 1, true);
    view.setUint32(4, ++qa.visemeSeq, true);
    view.setFloat32(8, rms, true);
    view.setFloat32(12, aa, true);
    view.setFloat32(16, 0.25, true);
    view.setFloat32(20, 0.15, true);
    view.setFloat32(24, 0.2, true);
    view.setFloat32(28, 0.35, true);
    sock.receive(buf);
    return true;
  };

  window.__qaMakeCorruptGlbWithValidVrmHeader = () => {
    const jsonObj = {
      asset: { version: '2.0' },
      extensions: {
        VRM: {
          meta: { title: 'CorruptBodyVRM' },
          humanoid: { humanBones: [{ bone: 'hips', node: 0 }] },
        },
      },
      buffers: [{ byteLength: 4096 }],
      bufferViews: [{ buffer: 0, byteOffset: 0, byteLength: 4096 }],
      accessors: [{ bufferView: 0, componentType: 5126, count: 64, type: 'VEC3' }],
      meshes: [{ primitives: [{ attributes: { POSITION: 0 } }] }],
      nodes: [{ mesh: 0 }],
      scenes: [{ nodes: [0] }],
      scene: 0,
    };
    let jsonStr = JSON.stringify(jsonObj);
    while (jsonStr.length % 4 !== 0) jsonStr += ' ';
    const jsonBytes = new TextEncoder().encode(jsonStr);
    const binBytes = new Uint8Array([0xde, 0xad, 0xbe, 0xef, 0x00, 0x11, 0x22, 0x33]);
    const totalLength = 12 + 8 + jsonBytes.byteLength + 8 + binBytes.byteLength;
    const out = new Uint8Array(totalLength);
    const view = new DataView(out.buffer);
    view.setUint32(0, 0x46546c67, true); // 'glTF'
    view.setUint32(4, 2, true);
    view.setUint32(8, totalLength, true);
    view.setUint32(12, jsonBytes.byteLength, true);
    view.setUint32(16, 0x4e4f534a, true); // 'JSON'
    out.set(jsonBytes, 20);
    const binOff = 20 + jsonBytes.byteLength;
    view.setUint32(binOff, binBytes.byteLength, true);
    view.setUint32(binOff + 4, 0x004e4942, true); // 'BIN\0'
    out.set(binBytes, binOff + 8);
    return new File([out], 'corrupt_body.vrm', { type: 'application/octet-stream' });
  };

  window.pywebview = {
    api: {
      get_ws_config: async () => ({ url: 'ws://127.0.0.1:23999/v1', token: 'mock-avatar-token' }),
      get_avatar: async () => ({ ...qa.currentAvatar }),
      get_overlay_state: async () => ({ ...qa.overlayState }),
      set_avatar_anchor: async (anchor) => {
        qa.calls.push(['set_avatar_anchor', anchor]);
        qa.overlayState.anchor = anchor;
        return { ...qa.overlayState };
      },
      hold_avatar: async (hold) => { qa.calls.push(['hold_avatar', hold]); return true; },
      move_avatar: async (x, y) => { qa.calls.push(['move_avatar', x, y]); return true; },
      on_avatar_click: async () => { qa.calls.push(['on_avatar_click']); return true; },
      toggle_click_through: async (v) => { qa.calls.push(['toggle_click_through', v]); return v; },
      get_avatar_chunk: async (model, offset) => {
        qa.calls.push(['get_avatar_chunk', model, offset]);
        // Intentionally truncated base64 chunk to verify corrupt local-library handling.
        return btoa('BAD');
      },
    },
  };
}

function dashboardFixture() {
  const qa = window.__qa = {
    sockets: [],
    calls: [],
    docHidden: false,
    pageErrors: [],
    consoleErrors: [],
    phase: 'boot',
    rafDraws: 0,
    contextsCreated: { '2d': 0, webgl: 0, webgl2: 0, other: 0 },
    contextLost: [],
    currentAvatar: { kind: '2d', model: 'astra-vector', custom: false, pose: 'standing' },
    overlayState: { anchor: 'free', pose: 'standing', visible: true, scale: 100, hotkey: 'Alt+Z' },
    library: [
      { kind: '3d', model: 'astra-vrm', label: 'Астра' },
      { kind: '3d', model: 'white-haired-girl', label: 'White Haired Girl' },
      { kind: '2.5d', model: 'astra-portrait', label: 'Астра · Параллакс' },
      { kind: '2.5d', model: 'kujira', label: 'Kujira · LivLiv' },
      { kind: '2d', model: 'astra-vector', label: 'Астра · Рисунок' },
    ],
  };

  Object.defineProperty(document, 'hidden', { configurable: true, get: () => qa.docHidden });

  window.addEventListener('error', (event) => {
    qa.pageErrors.push({ type: 'error', phase: qa.phase, message: event.message || String(event.error || '') });
  });
  window.addEventListener('unhandledrejection', (event) => {
    qa.pageErrors.push({ type: 'unhandledrejection', phase: qa.phase, message: event.reason?.message || String(event.reason || '') });
  });

  const origConsoleError = console.error.bind(console);
  console.error = (...args) => {
    qa.consoleErrors.push({ phase: qa.phase, text: args.map((a) => (a instanceof Error ? a.message : String(a))).join(' ') });
    return origConsoleError(...args);
  };

  const origGetContext = HTMLCanvasElement.prototype.getContext;
  const hookedCanvases = new WeakSet();
  HTMLCanvasElement.prototype.getContext = function patchedGetContext(type, ...rest) {
    const ctx = origGetContext.call(this, type, ...rest);
    if (ctx) {
      const bucket = type === '2d' || type === 'webgl' || type === 'webgl2' ? type : 'other';
      qa.contextsCreated[bucket] += 1;
      if ((type === 'webgl' || type === 'webgl2') && !hookedCanvases.has(this)) {
        hookedCanvases.add(this);
        const canvasEl = this;
        canvasEl.addEventListener('webglcontextlost', () => {
          qa.contextLost.push({
            phase: qa.phase,
            canvasId: canvasEl.id || '',
            ariaLabel: canvasEl.getAttribute('aria-label') || '',
            isMainCanvas: canvasEl.id === 'model-preview-canvas',
            connected: canvasEl.isConnected,
          });
        });
      }
    }
    return ctx;
  };

  const origRaf = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = (cb) => origRaf((ts) => {
    qa.rafDraws += 1;
    return cb(ts);
  });

  window.WebSocket = class MockWebSocket extends EventTarget {
    static OPEN = 1;
    constructor(url) {
      super();
      this.url = url;
      this.readyState = 0;
      this.sent = [];
      qa.sockets.push(this);
    }
    open() { this.readyState = 1; this.dispatchEvent(new Event('open')); }
    send(text) { this.sent.push(JSON.parse(text)); }
    close() { this.readyState = 3; this.dispatchEvent(new Event('close')); }
    receive(data) {
      const payload = data instanceof ArrayBuffer ? data : JSON.stringify({ v: 1, ...data });
      this.dispatchEvent(new MessageEvent('message', { data: payload }));
    }
  };

  window.pywebview = {
    api: {
      get_ws_config: async () => ({ url: 'ws://127.0.0.1:23998/v1', token: 'mock-dash-token' }),
      get_settings: async () => ({ theme: 'obsidian', mode: 'chat', voice: 'xenia' }),
      get_profile: async () => ({
        name: 'QA', city: 'Ташкент', persona: '', provider: 'none', model: '', volume: 100,
        microphone: '', wake_name: 'Астра', wake_only: true, memory: false, web: false, auto_city: false,
        offline: true, native: false, keys: {}, mcp_url: '', mcp_tools: '', folder: '',
      }),
      get_audio_input_state: async () => ({ available: false, running: false, devices: [], selected: '', active: '', error: '' }),
      get_offline_stt_state: async () => ({ available: false, running: false, error: '' }),
      get_click_through: async () => false,
      get_commands: async () => [],
      get_avatar_library: async () => qa.library.slice(),
      get_avatar: async () => ({ ...qa.currentAvatar }),
      set_avatar: async (kind, model) => {
        qa.calls.push(['set_avatar', kind, model]);
        qa.currentAvatar = { kind, model, custom: model === 'white-haired-girl', pose: qa.overlayState.pose };
        return { ...qa.currentAvatar };
      },
      get_overlay_state: async () => ({ ...qa.overlayState }),
      set_avatar_anchor: async (anchor) => {
        qa.calls.push(['set_avatar_anchor', anchor]);
        const pose = ['walk', 'auto'].includes(anchor) ? 'walking' : ['window', 'taskbar_sit'].includes(anchor) ? 'sitting' : 'standing';
        qa.overlayState = { ...qa.overlayState, anchor, pose };
        return { ...qa.overlayState };
      },
      set_avatar_scale: async (scale) => { qa.overlayState.scale = scale; return { ...qa.overlayState }; },
      avatar_gesture: async (emotion, gesture) => { qa.calls.push(['avatar_gesture', emotion, gesture]); return { ok: true }; },
    },
  };
}

function assertNoExternalRequests(events, origin) {
  const external = events
    .filter((e) => e.method === 'Network.requestWillBeSent')
    .map((e) => e.params.request.url)
    .filter((url) => /^https?:/.test(url) && !url.startsWith(`${origin}/`));
  assert.deepEqual(external, [], `Unexpected external HTTP requests: ${external.join(', ')}`);
}

const reportSummary = {
  generatedAt: new Date().toISOString(),
  modelsTested: MODELS.map((m) => `${m.kind}/${m.model}`),
  overlay: null,
  dashboardPreview: null,
};

test('Overlay avatar · 30 sequential switches, poses/emotions/hide-restore, rapid burst, corrupt files & telemetry', {
  skip: !existsSync(edge),
  timeout: 180000,
}, async (t) => {
  const { command, events, origin, evaluate, setViewport, navigate, shot } = await openEdge(t, overlayFixture, SHOTS_DIR || undefined);
  await command('Performance.enable');
  await command('HeapProfiler.enable');
  await setViewport(360, 514);
  await navigate('avatar/avatar.html');

  // Connect and authenticate WS stub
  await until(() => evaluate('window.__qa.sockets.length > 0'), 'mock avatar websocket');
  const sentAuth = await evaluate('window.__qa.sockets.at(-1).open(); window.__qa.sockets.at(-1).sent');
  assert.deepEqual(sentAuth, [{ v: 1, type: 'auth', role: 'avatar', token: 'mock-avatar-token' }]);
  await evaluate(`window.__qa.sockets.at(-1).receive({ type: 'ready' })`);
  await until(() => evaluate('window.avatar?.isReady() && window.avatarController?.stream?.state === "ready"'), 'initial overlay ready');
  await evaluate("document.body.style.setProperty('background', '#5e7396', 'important')");

  // Instrument draw() and switchCharacter() cleanly without mutating production files
  await evaluate(`(() => {
    const ctrl = window.avatarController;
    const origDraw = ctrl.draw;
    ctrl.draw = function instrumentedDraw(now) {
      const before = this.lastFrameAt;
      window.__qa.drawCount += 1;
      const res = origDraw.call(this, now);
      if (this.viewer && this.lastFrameAt !== before) window.__qa.renderCount += 1;
      return res;
    };
    const origSwitch = ctrl.switchCharacter.bind(ctrl);
    ctrl.switchCharacter = async function instrumentedSwitch(state) {
      const t0 = performance.now();
      try {
        return await origSwitch(state);
      } finally {
        window.__qa.switchExecutions.push({
          phase: window.__qa.phase,
          kind: state?.kind || null,
          model: state?.model || (state?.customFile ? 'customFile' : null),
          ms: Number((performance.now() - t0).toFixed(2)),
          error: ctrl._lastError || null,
        });
      }
    };
  })()`);

  const setPhase = (phase) => evaluate(`window.__qa.phase = ${JSON.stringify(phase)}`);
  const wsSend = (msg) => evaluate(`window.__qa.sockets.at(-1).receive(${JSON.stringify(msg)})`);

  async function switchViaWsAndMeasure(entry, pose = 'standing') {
    const ms = await evaluate(`(async () => {
      const t0 = performance.now();
      window.__qa.sockets.at(-1).receive(${JSON.stringify({
        type: 'avatar.cue',
        kind: entry.kind,
        model: entry.model,
        custom: entry.custom,
        pose,
      })});
      await window.avatarController.loading;
      return performance.now() - t0;
    })()`);
    return Number(ms.toFixed(2));
  }

  async function inspectDomAndState() {
    return evaluate(`(() => ({
      isReady: window.avatar.isReady(),
      lastError: window.avatarController._lastError || null,
      kind: window.avatar.getViewer()?.kind || null,
      model: window.avatar.getViewer()?.model || null,
      pose: window.avatar.getPose(),
      viewerPose: window.avatar.getViewer()?.pose || null,
      canvases: document.querySelectorAll('canvas').length,
      svgs: document.querySelectorAll('svg').length,
      outfits: document.querySelectorAll('.avatar-outfit').length,
      kujiraCanvases: document.querySelectorAll('canvas.kujira').length,
      mainCanvasVisibility: document.getElementById('avatar-canvas')?.style.visibility || '',
      loadingHidden: document.getElementById('loading-overlay')?.hidden ?? null,
      statusLabel: document.getElementById('status-label')?.textContent?.trim() || '',
      frameId: window.avatarController.frameId,
      frameTimer: window.avatarController.frameTimer,
      containerHidden: window.avatarController.container.hidden,
    }))()`);
  }

  // 1. Cold initial snapshot
  await setPhase('cold');
  const coldSnapshot = await collectGcSnapshot(command, evaluate, 'cold-initial');

  // 2. Warmup: 1 complete cycle across all available models, ending on 3d/astra-vrm
  await setPhase('warmup');
  const warmupOrder = [
    ...MODELS.filter((m) => m.model !== 'astra-vrm'),
    MODELS.find((m) => m.model === 'astra-vrm'),
  ];
  const warmupTimings = [];
  for (const entry of warmupOrder) {
    const ms = await switchViaWsAndMeasure(entry, 'standing');
    warmupTimings.push({ model: `${entry.kind}/${entry.model}`, ms });
    const st = await inspectDomAndState();
    assert.equal(st.lastError, null, `warmup error for ${entry.model}: ${st.lastError}`);
    assert.equal(st.isReady, true, `warmup ready for ${entry.model}`);
    assert.equal(st.kind, entry.kind);
    assert.equal(st.model, entry.model);
    const exp = expectedDomFor(entry);
    assert.equal(st.canvases, exp.canvases, `warmup canvases for ${entry.model}`);
    assert.equal(st.svgs, exp.svgs, `warmup svgs for ${entry.model}`);
    assert.equal(st.outfits, exp.outfits, `warmup outfits for ${entry.model}`);
    await wait(120);
    await shot(`overlay-warmup-${entry.model}`);
  }
  const warmupBaseline = await collectGcSnapshot(command, evaluate, 'after-warmup-astra-vrm');

  // 3. 30 sequential switches (6 full cycles across all 5 models, each cycle ending on 3d/astra-vrm)
  await setPhase('stress-30');
  const stressSchedule = [];
  while (stressSchedule.length < 30) {
    for (const entry of warmupOrder) {
      if (stressSchedule.length < 30) stressSchedule.push(entry);
    }
  }

  const switchRecords = [];
  const memoryCheckpoints = [coldSnapshot, warmupBaseline];
  const inlineHideResults = [];

  for (let i = 0; i < stressSchedule.length; i++) {
    const entry = stressSchedule[i];
    const emotion = EMOTIONS[i % EMOTIONS.length];
    const gesture = i % 3 === 0 ? 'wave' : 'none';
    const ms = await switchViaWsAndMeasure(entry, 'standing');
    const st = await inspectDomAndState();
    const exp = expectedDomFor(entry);

    assert.equal(st.isReady, true, `step ${i + 1} (${entry.model}) not ready`);
    assert.equal(st.lastError, null, `step ${i + 1} (${entry.model}) error: ${st.lastError}`);
    assert.equal(st.kind, entry.kind, `step ${i + 1} kind mismatch`);
    assert.equal(st.model, entry.model, `step ${i + 1} model mismatch`);
    assert.equal(st.canvases, exp.canvases, `step ${i + 1} (${entry.model}) leaked canvas`);
    assert.equal(st.svgs, exp.svgs, `step ${i + 1} (${entry.model}) leaked svg`);
    assert.equal(st.outfits, exp.outfits, `step ${i + 1} (${entry.model}) leaked outfit`);
    assert.equal(st.kujiraCanvases, exp.kujiraCanvases, `step ${i + 1} (${entry.model}) kujira canvas`);

    // Exercise walking -> sitting -> emotion/wave -> binary viseme
    await wsSend({ type: 'avatar.overlay', anchor: 'walk', pose: 'walking', direction: i % 2 ? 1 : -1 });
    await wait(55);
    assert.equal(await evaluate('window.avatar.getViewer().pose'), 'walking', `step ${i + 1} walking`);

    await wsSend({ type: 'avatar.overlay', anchor: 'taskbar_sit', pose: 'sitting' });
    await wait(55);
    assert.equal(await evaluate('window.avatar.getViewer().pose'), 'sitting', `step ${i + 1} sitting`);

    await wsSend({ type: 'avatar.cue', emotion, gesture });
    await evaluate('window.__qaSendViseme(0.75, 0.7)');
    await wait(45);

    // Exercise hide & restore on 5 steps (once per model type)
    if (i % 6 === 0 || i === 4) {
      await wsSend({ type: 'avatar.overlay', visible: false });
      await wait(60);
      const beforeHidden = await evaluate('({ draw: window.__qa.drawCount, frameId: window.avatarController.frameId, frameTimer: window.avatarController.frameTimer, hidden: window.avatarController.container.hidden })');
      await wsSend({ type: 'avatar.state', x: 240, y: 180 });
      await wsSend({ type: 'avatar.cue', emotion: 'happy', gesture: 'wave' });
      await evaluate('window.__qaSendViseme(0.9, 0.85)');
      await wait(260);
      const afterHidden = await evaluate('window.__qa.drawCount');
      assert.equal(beforeHidden.hidden, true, `step ${i + 1} container should be hidden`);
      assert.equal(beforeHidden.frameId, null, `step ${i + 1} frameId should be null while hidden`);
      assert.equal(beforeHidden.frameTimer, null, `step ${i + 1} frameTimer should be null while hidden`);
      assert.equal(afterHidden - beforeHidden.draw, 0, `step ${i + 1} (${entry.model}) drew while hidden!`);

      await wsSend({ type: 'avatar.overlay', visible: true });
      await until(() => evaluate(`window.__qa.drawCount > ${afterHidden}`), `step ${i + 1} resume draw`);
      inlineHideResults.push({ step: i + 1, model: `${entry.kind}/${entry.model}`, hiddenDraws: afterHidden - beforeHidden.draw, resumed: true });
    }

    switchRecords.push({
      step: i + 1,
      key: `${entry.kind}/${entry.model}`,
      ms,
      emotion,
      gesture,
      canvases: st.canvases,
      svgs: st.svgs,
      outfits: st.outfits,
    });

    // Periodic GC memory checkpoints on the exact same model (3d/astra-vrm at steps 10, 20, 30)
    if (i === 9 || i === 19 || i === 29) {
      memoryCheckpoints.push(await collectGcSnapshot(command, evaluate, `after-switch-${i + 1}-${entry.model}`));
    }
  }

  // 4. Dedicated hidden-window draw-stop verification (all 3 mechanisms: overlayHidden, document.hidden, fullscreen)
  await setPhase('hidden-render-stop');
  const hideChecks = [];
  for (const target of [MODELS.find((m) => m.model === 'astra-vrm'), MODELS.find((m) => m.model === 'kujira')]) {
    await switchViaWsAndMeasure(target, 'walking');
    await wsSend({ type: 'avatar.overlay', anchor: 'walk', pose: 'walking', visible: true });
    const visStart = await evaluate('window.__qa.drawCount');
    await wait(260);
    const visDraws = (await evaluate('window.__qa.drawCount')) - visStart;
    assert.ok(visDraws >= 3, `Expected active draws while visible for ${target.model}, got ${visDraws}`);

    for (const mode of ['overlayHidden', 'documentHidden', 'fullscreen']) {
      if (mode === 'overlayHidden') await wsSend({ type: 'avatar.overlay', visible: false });
      if (mode === 'documentHidden') await evaluate('window.__qa.docHidden = true; document.dispatchEvent(new Event("visibilitychange"))');
      if (mode === 'fullscreen') await wsSend({ type: 'avatar.state', fullscreen: true });
      await wait(60);
      const hidStart = await evaluate('window.__qa.drawCount');
      // Stimulate with gaze, emotion, wave and lipsync while hidden
      await wsSend({ type: 'avatar.state', x: 180, y: 120 });
      await wsSend({ type: 'avatar.cue', emotion: 'surprised', gesture: 'wave' });
      await evaluate('window.__qaSendViseme(0.85, 0.8)');
      await wait(420);
      const hidEnd = await evaluate('window.__qa.drawCount');
      const timerState = await evaluate('({ frameId: window.avatarController.frameId, frameTimer: window.avatarController.frameTimer, hidden: window.avatarController.container.hidden })');
      assert.equal(timerState.hidden, true, `${target.model}/${mode} container hidden`);
      assert.equal(timerState.frameId, null, `${target.model}/${mode} frameId null`);
      assert.equal(timerState.frameTimer, null, `${target.model}/${mode} frameTimer null`);
      assert.equal(hidEnd - hidStart, 0, `${target.model}/${mode} must not draw while hidden`);

      if (mode === 'overlayHidden') await wsSend({ type: 'avatar.overlay', visible: true });
      if (mode === 'documentHidden') await evaluate('window.__qa.docHidden = false; document.dispatchEvent(new Event("visibilitychange"))');
      if (mode === 'fullscreen') await wsSend({ type: 'avatar.state', fullscreen: false });
      await until(() => evaluate(`window.__qa.drawCount > ${hidEnd}`), `${target.model}/${mode} resume`);
      const resumeDelta = (await evaluate('window.__qa.drawCount')) - hidEnd;
      hideChecks.push({ model: `${target.kind}/${target.model}`, mode, visibleDraws260ms: visDraws, hiddenDraws420ms: hidEnd - hidStart, resumedDraws: resumeDelta });
    }
  }

  // 5. Rapid switching burst (verify last selected model wins + measure queue behavior)
  await setPhase('rapid-burst');
  const burst1 = [
    MODELS[0], // 2d
    MODELS[3], // astra-vrm
    MODELS[2], // kujira
    MODELS[1], // astra-portrait
    ...(HAS_WHITE_VRM ? [MODELS[4]] : []), // white-haired-girl
    MODELS[0], // 2d
    MODELS[2], // kujira
    MODELS[3], // astra-vrm
    MODELS[1], // astra-portrait
    HAS_WHITE_VRM ? MODELS[4] : MODELS[2], // winner 1
  ];
  const burst1Winner = burst1.at(-1);
  const beforeBurstExec = await evaluate('window.__qa.switchExecutions.length');
  const burst1Ms = await evaluate(`(async () => {
    const seq = ${JSON.stringify(burst1)};
    const t0 = performance.now();
    for (const item of seq) {
      window.__qa.sockets.at(-1).receive({
        type: 'avatar.cue',
        kind: item.kind,
        model: item.model,
        custom: item.custom,
        pose: 'walking',
      });
    }
    await window.avatarController.loading;
    return Number((performance.now() - t0).toFixed(2));
  })()`);
  const burst1ExecCount = (await evaluate('window.__qa.switchExecutions.length')) - beforeBurstExec;
  const burst1State = await inspectDomAndState();
  const burst1Exp = expectedDomFor(burst1Winner);
  assert.equal(burst1State.isReady, true, 'burst1 final ready');
  assert.equal(burst1State.lastError, null, `burst1 error: ${burst1State.lastError}`);
  assert.equal(burst1State.kind, burst1Winner.kind, 'burst1 winner kind');
  assert.equal(burst1State.model, burst1Winner.model, 'burst1 winner model');
  assert.equal(burst1State.canvases, burst1Exp.canvases, 'burst1 canvases');
  assert.equal(burst1State.svgs, burst1Exp.svgs, 'burst1 svgs');
  assert.equal(burst1State.outfits, burst1Exp.outfits, 'burst1 outfits');
  await wait(140);
  await shot('overlay-rapid-burst-1-winner');

  // Second rapid burst ending on Kujira (WebGL2 LivLiv) with 15ms staggered arrival
  const burst2 = [MODELS[3], MODELS[0], MODELS[1], MODELS[2], MODELS[3], MODELS[2]];
  const burst2Winner = burst2.at(-1);
  const beforeBurst2Exec = await evaluate('window.__qa.switchExecutions.length');
  const burst2Ms = await evaluate(`(async () => {
    const seq = ${JSON.stringify(burst2)};
    const t0 = performance.now();
    for (const item of seq) {
      window.__qa.sockets.at(-1).receive({
        type: 'avatar.cue',
        kind: item.kind,
        model: item.model,
        custom: item.custom,
        pose: 'sitting',
      });
      await new Promise((r) => setTimeout(r, 15));
    }
    await window.avatarController.loading;
    return Number((performance.now() - t0).toFixed(2));
  })()`);
  const burst2ExecCount = (await evaluate('window.__qa.switchExecutions.length')) - beforeBurst2Exec;
  const burst2State = await inspectDomAndState();
  const burst2Exp = expectedDomFor(burst2Winner);
  assert.equal(burst2State.isReady, true, 'burst2 final ready');
  assert.equal(burst2State.lastError, null, `burst2 error: ${burst2State.lastError}`);
  assert.equal(burst2State.kind, burst2Winner.kind, 'burst2 winner kind');
  assert.equal(burst2State.model, burst2Winner.model, 'burst2 winner model');
  assert.equal(burst2State.canvases, burst2Exp.canvases, 'burst2 canvases');
  assert.equal(burst2State.svgs, burst2Exp.svgs, 'burst2 svgs');
  assert.equal(burst2State.outfits, burst2Exp.outfits, 'burst2 outfits');
  await wait(140);
  await shot('overlay-rapid-burst-2-kujira');

  // 6. Corrupted file cases & post-error recovery
  await setPhase('corrupt-files');
  const corruptResults = [];

  // 6a: Invalid magic bytes VRM
  await evaluate(`(async () => {
    const bad = new File([new Uint8Array(64).fill(0x41)], 'broken_magic.vrm', { type: 'application/octet-stream' });
    await window.avatar.loadCustomFile(bad, '3d');
  })()`);
  const err6a = await inspectDomAndState();
  assert.equal(err6a.isReady, false, '6a should not be ready');
  assert.ok(err6a.lastError && err6a.lastError.length > 0, '6a should record _lastError');
  assert.equal(err6a.loadingHidden, true, '6a loading overlay hidden');
  assert.equal(err6a.statusLabel, 'Ошибка загрузки модели');
  assert.equal(err6a.canvases, 1, '6a no leftover canvases');
  assert.equal(err6a.svgs, 1, '6a no leftover svgs');
  assert.equal(err6a.outfits, 0, '6a no leftover outfits');
  await shot('overlay-corrupt-vrm-error');
  const rec6aMs = await switchViaWsAndMeasure(MODELS[2], 'standing'); // kujira
  const rec6a = await inspectDomAndState();
  assert.equal(rec6a.isReady, true, '6a recovery ready');
  assert.equal(rec6a.lastError, null, '6a recovery cleared _lastError');
  assert.equal(rec6a.model, 'kujira');
  corruptResults.push({ case: 'bad-magic-vrm', error: err6a.lastError, recoveredTo: '2.5d/kujira', recoveryMs: rec6aMs });

  // 6b: Valid GLB+VRM header with corrupted/truncated binary chunk (fails in GLTFLoader)
  await evaluate(`(async () => {
    const bad = window.__qaMakeCorruptGlbWithValidVrmHeader();
    await window.avatar.loadCustomFile(bad, '3d');
  })()`);
  const err6b = await inspectDomAndState();
  assert.equal(err6b.isReady, false, '6b should not be ready');
  assert.ok(err6b.lastError && err6b.lastError.length > 0, '6b should record _lastError');
  assert.equal(err6b.canvases, 1, '6b no leftover canvases');
  assert.equal(err6b.svgs, 1, '6b no leftover svgs');
  const rec6bMs = await switchViaWsAndMeasure(MODELS[3], 'walking'); // astra-vrm
  const rec6b = await inspectDomAndState();
  assert.equal(rec6b.isReady, true, '6b recovery ready');
  assert.equal(rec6b.lastError, null, '6b recovery cleared _lastError');
  assert.equal(rec6b.model, 'astra-vrm');
  corruptResults.push({ case: 'valid-header-corrupt-body-vrm', error: err6b.lastError, recoveredTo: '3d/astra-vrm', recoveryMs: rec6bMs });

  // 6c: Valid PNG header with corrupt image body (fails in createImageBitmap)
  await evaluate(`(async () => {
    const badPng = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0xde, 0xad, 0xbe, 0xef, 0x12, 0x34, 0x56, 0x78]);
    const file = new File([badPng], 'corrupt.png', { type: 'image/png' });
    await window.avatar.loadCustomFile(file, '2.5d');
  })()`);
  const err6c = await inspectDomAndState();
  assert.equal(err6c.isReady, false, '6c should not be ready');
  assert.ok(err6c.lastError && err6c.lastError.length > 0, '6c should record _lastError');
  assert.equal(err6c.canvases, 1, '6c no leftover canvases');
  assert.equal(err6c.svgs, 1, '6c no leftover svgs');
  const rec6cMs = await switchViaWsAndMeasure(MODELS[0], 'standing'); // 2d
  const rec6c = await inspectDomAndState();
  assert.equal(rec6c.isReady, true, '6c recovery ready');
  assert.equal(rec6c.lastError, null);
  assert.equal(rec6c.model, 'astra-vector');
  corruptResults.push({ case: 'valid-header-corrupt-png-25d', error: err6c.lastError, recoveredTo: '2d/astra-vector', recoveryMs: rec6cMs });

  // 6d: Truncated local-library chunk over bridge
  await evaluate(`(async () => {
    await window.avatarController.loadModel({
      kind: '3d',
      model: 'local-' + 'a'.repeat(64),
      size: 4096,
      label: 'BrokenLocal',
    });
  })()`);
  const err6d = await inspectDomAndState();
  assert.equal(err6d.isReady, false, '6d should not be ready');
  assert.ok(err6d.lastError && err6d.lastError.includes('Неполный файл'), `6d expected chunk error, got ${err6d.lastError}`);
  assert.equal(err6d.canvases, 1, '6d no leftover canvases');
  const rec6dMs = await switchViaWsAndMeasure(MODELS[3], 'standing'); // back to astra-vrm for final GC snapshot
  const rec6d = await inspectDomAndState();
  assert.equal(rec6d.isReady, true, '6d recovery ready');
  assert.equal(rec6d.lastError, null);
  assert.equal(rec6d.model, 'astra-vrm');
  await wait(140);
  await shot('overlay-post-error-recovery');
  corruptResults.push({ case: 'truncated-local-chunk', error: err6d.lastError, recoveredTo: '3d/astra-vrm', recoveryMs: rec6dMs });

  // 7. Post-error GC snapshot + extra 5-model cooldown cycle to separate steady-state leak from one-time JIT/engine caches
  await setPhase('post-error-gc');
  const postErrorSnapshot = await collectGcSnapshot(command, evaluate, 'post-error-astra-vrm');
  memoryCheckpoints.push(postErrorSnapshot);

  await setPhase('cooldown-5');
  for (const entry of warmupOrder) {
    await switchViaWsAndMeasure(entry, 'standing');
  }
  const finalSnapshot = await collectGcSnapshot(command, evaluate, 'cooldown-final-astra-vrm');
  memoryCheckpoints.push(finalSnapshot);

  // Collect telemetry & verify zero unhandled exceptions / external requests / main-canvas WebGL context loss
  const telemetry = await evaluate(`({
    pageErrors: window.__qa.pageErrors,
    consoleErrors: window.__qa.consoleErrors,
    contextsCreated: window.__qa.contextsCreated,
    contextLost: window.__qa.contextLost,
    contextRestored: window.__qa.contextRestored,
    totalDrawCount: window.__qa.drawCount,
  })`);

  const cdpExceptions = events
    .filter((e) => e.method === 'Runtime.exceptionThrown')
    .map((e) => e.params.exceptionDetails.exception?.description || e.params.exceptionDetails.text);
  const unexpectedConsoleErrors = telemetry.consoleErrors.filter((e) => e.phase !== 'corrupt-files');
  const mainCanvasLosses = telemetry.contextLost.filter((e) => e.isMainCanvas);
  const connectedCanvasLosses = telemetry.contextLost.filter((e) => e.connected);

  assert.deepEqual(cdpExceptions, [], `CDP uncaught exceptions: ${cdpExceptions.join(' | ')}`);
  assert.deepEqual(telemetry.pageErrors, [], `Unhandled page errors: ${JSON.stringify(telemetry.pageErrors)}`);
  assert.deepEqual(unexpectedConsoleErrors, [], `Unexpected console errors outside corrupt-files: ${JSON.stringify(unexpectedConsoleErrors)}`);
  assert.equal(mainCanvasLosses.length, 0, `Main #avatar-canvas lost WebGL context: ${JSON.stringify(mainCanvasLosses)}`);
  assert.equal(connectedCanvasLosses.length, 0, `Connected canvas lost WebGL context: ${JSON.stringify(connectedCanvasLosses)}`);
  assertNoExternalRequests(events, origin);

  const allMs = switchRecords.map((r) => r.ms);
  const byModel = {};
  for (const r of switchRecords) {
    (byModel[r.key] ??= []).push(r.ms);
  }
  const byModelSummary = Object.fromEntries(Object.entries(byModel).map(([k, arr]) => [k, summarizeTimings(arr)]));

  const heapDeltaFromWarmupMB = Number((finalSnapshot.jsHeapUsedMB - warmupBaseline.jsHeapUsedMB).toFixed(3));
  const heapDeltaDuring30MB = Number((memoryCheckpoints.find((c) => c.label.startsWith('after-switch-30')).jsHeapUsedMB - warmupBaseline.jsHeapUsedMB).toFixed(3));
  const heapDeltaCooldownMB = Number((finalSnapshot.jsHeapUsedMB - postErrorSnapshot.jsHeapUsedMB).toFixed(3));
  const listenersDelta = finalSnapshot.jsEventListeners - warmupBaseline.jsEventListeners;
  const nodesDelta = finalSnapshot.nodes - warmupBaseline.nodes;

  reportSummary.overlay = {
    warmupTimings,
    sequential30: {
      overall: summarizeTimings(allMs),
      byModel: byModelSummary,
      records: switchRecords,
    },
    inlineHideResults,
    hideChecks,
    rapidBursts: {
      burst1: {
        requestedCount: burst1.length,
        executedSwitches: burst1ExecCount,
        totalMs: burst1Ms,
        expectedWinner: `${burst1Winner.kind}/${burst1Winner.model}`,
        actualWinner: `${burst1State.kind}/${burst1State.model}`,
        dom: { canvases: burst1State.canvases, svgs: burst1State.svgs, outfits: burst1State.outfits },
      },
      burst2: {
        requestedCount: burst2.length,
        executedSwitches: burst2ExecCount,
        totalMs: burst2Ms,
        expectedWinner: `${burst2Winner.kind}/${burst2Winner.model}`,
        actualWinner: `${burst2State.kind}/${burst2State.model}`,
        dom: { canvases: burst2State.canvases, svgs: burst2State.svgs, outfits: burst2State.outfits },
      },
    },
    corruptResults,
    memoryCheckpoints,
    deltasFromWarmup: {
      jsHeapDuring30MB: heapDeltaDuring30MB,
      jsHeapFinalMB: heapDeltaFromWarmupMB,
      jsHeapCooldownDeltaMB: heapDeltaCooldownMB,
      nodesFinal: nodesDelta,
      jsEventListenersFinal: listenersDelta,
    },
    webgl: {
      contextsCreated: telemetry.contextsCreated,
      contextLostTotal: telemetry.contextLost.length,
      contextLostMainCanvas: mainCanvasLosses.length,
      contextLostConnected: connectedCanvasLosses.length,
      contextLostDetachedExpectedFromLivLivRelease: telemetry.contextLost.filter((e) => !e.connected).length,
      contextRestored: telemetry.contextRestored.length,
    },
    errors: {
      cdpExceptions: cdpExceptions.length,
      pageErrors: telemetry.pageErrors.length,
      unexpectedConsoleErrors: unexpectedConsoleErrors.length,
      expectedCorruptConsoleErrors: telemetry.consoleErrors.filter((e) => e.phase === 'corrupt-files').length,
    },
  };

  console.log('OVERLAY_QA_SUMMARY=' + JSON.stringify({
    overallMs: reportSummary.overlay.sequential30.overall,
    byModel: byModelSummary,
    memoryCheckpoints: memoryCheckpoints.map((c) => ({
      label: c.label,
      jsHeapUsedMB: c.jsHeapUsedMB,
      jsHeapTotalMB: c.jsHeapTotalMB,
      nodes: c.nodes,
      jsEventListeners: c.jsEventListeners,
      canvases: c.canvases,
      svgs: c.svgs,
      webglMemory: c.webglMemory,
      webglPrograms: c.webglPrograms,
    })),
    deltasFromWarmup: reportSummary.overlay.deltasFromWarmup,
    rapidBursts: reportSummary.overlay.rapidBursts,
    hideChecks,
    corruptResults,
    webgl: reportSummary.overlay.webgl,
    errors: reportSummary.overlay.errors,
  }));

  if (SHOTS_DIR) {
    await mkdir(SHOTS_DIR, { recursive: true });
    await writeFile(join(SHOTS_DIR, 'metrics.json'), JSON.stringify(reportSummary, null, 2), 'utf8');
  }
});

test('Dashboard model preview (model_preview.mjs) · UI switches, rapid hide/show, corrupt upload rollback & draw-stop', {
  skip: !existsSync(edge),
  timeout: 120000,
}, async (t) => {
  const { command, events, origin, evaluate, setViewport, navigate, shot, click } = await openEdge(t, dashboardFixture, SHOTS_DIR || undefined);
  await command('Performance.enable');
  await command('HeapProfiler.enable');
  await setViewport(1080, 720);
  await navigate('dashboard/dashboard.html');
  await until(() => evaluate('window.__qa.sockets.length > 0'), 'mock dashboard ws');
  await evaluate(`window.__qa.sockets.at(-1).open(); window.__qa.sockets.at(-1).receive({ type: 'ready' })`);
  await click('[data-tab="model"]');
  await until(() => evaluate('document.querySelector(".tab-pane.active")?.id === "tab-model"'), 'model tab active');
  await until(() => evaluate('!document.getElementById("avatar-kind").disabled && !document.querySelector("#model-preview-cues button").disabled'), 'preview controls ready');

  const previewDom = () => evaluate(`(() => {
    const box = document.querySelector('.model-preview');
    return {
      canvases: box ? box.querySelectorAll('canvas').length : -1,
      svgs: box ? box.querySelectorAll('svg').length : -1,
      outfits: box ? box.querySelectorAll('.avatar-outfit').length : -1,
      mainCanvasVisibility: document.getElementById('model-preview-canvas')?.style.visibility || '',
      kindVal: document.getElementById('avatar-kind')?.value || '',
      kindDisabled: document.getElementById('avatar-kind')?.disabled,
      modelVal: document.getElementById('avatar-model')?.value || '',
      modelDisabled: document.getElementById('avatar-model')?.disabled,
      status: document.getElementById('model-preview-status')?.textContent?.trim() || '',
      feedback: document.getElementById('avatar-file-feedback')?.textContent?.trim() || '',
      feedbackTone: document.getElementById('avatar-file-feedback')?.dataset.tone || '',
    };
  })()`);

  async function selectModelViaUi(entry) {
    const t0 = Date.now();
    await evaluate(`(() => {
      const kindEl = document.getElementById('avatar-kind');
      const modelEl = document.getElementById('avatar-model');
      if (kindEl.value !== ${JSON.stringify(entry.kind)}) {
        kindEl.value = ${JSON.stringify(entry.kind)};
        kindEl.dispatchEvent(new Event('change', { bubbles: true }));
      } else if (modelEl.value !== ${JSON.stringify(entry.model)}) {
        modelEl.value = ${JSON.stringify(entry.model)};
        modelEl.dispatchEvent(new Event('change', { bubbles: true }));
      }
    })()`);
    await until(() => evaluate(`!document.getElementById('avatar-kind').disabled`), `kind switch settled (${entry.kind})`);
    const curModel = await evaluate(`document.getElementById('avatar-model').value`);
    if (curModel !== entry.model) {
      await evaluate(`(() => {
        const modelEl = document.getElementById('avatar-model');
        modelEl.value = ${JSON.stringify(entry.model)};
        modelEl.dispatchEvent(new Event('change', { bubbles: true }));
      })()`);
      await until(() => evaluate(`!document.getElementById('avatar-kind').disabled`), `model switch settled (${entry.model})`);
    }
    return Date.now() - t0;
  }

  // 1. Cycle through all 5 models via UI selects + check DOM counts
  const uiSwitchTimings = [];
  for (const entry of [MODELS[1], MODELS[2], MODELS[3], ...(HAS_WHITE_VRM ? [MODELS[4]] : []), MODELS[0]]) {
    const ms = await selectModelViaUi(entry);
    const dom = await previewDom();
    const exp = expectedPreviewDomFor(entry);
    assert.equal(dom.canvases, exp.canvases, `preview canvases for ${entry.model}`);
    assert.equal(dom.svgs, exp.svgs, `preview svgs for ${entry.model}`);
    assert.equal(dom.outfits, exp.outfits, `preview outfits for ${entry.model}`);
    assert.equal(dom.kindVal, entry.kind);
    assert.equal(dom.modelVal, entry.model);
    uiSwitchTimings.push({ model: `${entry.kind}/${entry.model}`, ms });
    if (entry.model === 'kujira') {
      await wait(150);
      await shot('dashboard-preview-kujira');
    }
  }

  // 2. Test walking/sitting anchor + cue button in preview
  await evaluate(`(() => {
    const a = document.getElementById('avatar-anchor');
    a.value = 'walk';
    a.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
  await click('#model-preview-cues button[data-emotion="happy"]');
  await wait(120);

  // 3. Test hidden draw-stop: document.hidden = true + tab switch away and back
  await evaluate('window.__qa.docHidden = true; document.dispatchEvent(new Event("visibilitychange"))');
  await wait(80);
  const rafBeforeHidden = await evaluate('window.__qa.rafDraws');
  await wait(350);
  const rafDuringHidden = (await evaluate('window.__qa.rafDraws')) - rafBeforeHidden;
  assert.equal(rafDuringHidden, 0, `Dashboard preview drew ${rafDuringHidden} frames while document.hidden=true`);
  await evaluate('window.__qa.docHidden = false; document.dispatchEvent(new Event("visibilitychange"))');
  await until(() => evaluate(`window.__qa.rafDraws > ${rafBeforeHidden}`), 'preview RAF resumed');

  // Tab switch away -> preview viewer must be disposed (only base canvas left)
  await click('[data-tab="home"]');
  await wait(100);
  const hiddenTabDom = await previewDom();
  assert.equal(hiddenTabDom.canvases, 1, 'tab-away should leave only base preview canvas');
  assert.equal(hiddenTabDom.svgs, 0, 'tab-away should leave 0 preview svgs');
  assert.equal(hiddenTabDom.outfits, 0, 'tab-away should leave 0 preview outfits');

  // Switch back to model tab & test rapid hide-during-load race
  await click('[data-tab="model"]');
  await until(() => evaluate(`!document.getElementById('avatar-kind').disabled && document.querySelectorAll('.model-preview canvas').length >= 1`), 'preview reloaded');

  // Trigger a heavy 3D load and immediately switch tabs away and back rapidly
  const rapidTabRace = await evaluate(`(async () => {
    const kindEl = document.getElementById('avatar-kind');
    kindEl.value = '3d';
    kindEl.dispatchEvent(new Event('change', { bubbles: true }));
    await new Promise(r => setTimeout(r, 10));
    document.querySelector('[data-tab="home"]').click();
    await new Promise(r => setTimeout(r, 15));
    document.querySelector('[data-tab="model"]').click();
    await new Promise(r => setTimeout(r, 15));
    document.querySelector('[data-tab="home"]').click();
    await new Promise(r => setTimeout(r, 15));
    document.querySelector('[data-tab="model"]').click();
    return true;
  })()`);
  assert.equal(rapidTabRace, true);
  await until(() => evaluate(`!document.getElementById('avatar-kind').disabled && !document.querySelector('#model-preview-cues button').disabled`), 'after rapid tab race settled', 15000);
  await wait(250);
  const afterTabRace = await previewDom();
  // Ensure DOM isn't duplicated and main canvas visibility is sane
  assert.ok(afterTabRace.canvases >= 1 && afterTabRace.canvases <= 3, `after rapid tab race canvases=${afterTabRace.canvases}`);
  assert.ok(afterTabRace.outfits <= 1, `after rapid tab race outfits=${afterTabRace.outfits}`);

  // 4. Test corrupted file uploads via #avatar-file-input (both bad magic VRM and corrupt PNG body) -> rollback + switch still works
  await evaluate('window.__qa.phase = "corrupt-upload"');
  await selectModelViaUi(MODELS[3]); // start from 3d/astra-vrm
  await evaluate(`(() => {
    const input = document.getElementById('avatar-file-input');
    const dt = new DataTransfer();
    dt.items.add(new File([new Uint8Array(40).fill(0x58)], 'broken.vrm', { type: 'application/octet-stream' }));
    input.files = dt.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
  await until(() => evaluate(`document.getElementById('avatar-file-feedback').dataset.tone === 'error'`), 'corrupt VRM feedback');
  const afterBadVrm = await previewDom();
  assert.equal(afterBadVrm.feedbackTone, 'error');
  assert.equal(afterBadVrm.canvases, 1, 'corrupt VRM kept valid 3D canvas clean');

  // Corrupt PNG (valid magic header, broken body — fails in createImageBitmap after validateImageBuffer)
  const badPngT0 = Date.now();
  await evaluate(`(() => {
    const input = document.getElementById('avatar-file-input');
    const dt = new DataTransfer();
    const badPng = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0xde, 0xad, 0xbe, 0xef, 0x11, 0x22, 0x33, 0x44]);
    dt.items.add(new File([badPng], 'broken.png', { type: 'image/png' }));
    input.files = dt.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
  await until(
    () => evaluate(`(() => {
      const el = document.getElementById('avatar-file-feedback');
      return el?.dataset.tone === 'error' && el.textContent.trim() !== ${JSON.stringify(afterBadVrm.feedback)};
    })()`),
    'corrupt PNG error feedback after rollback',
  );
  const corruptPngRollbackMs = Date.now() - badPngT0;
  const afterBadPng = await previewDom();
  assert.equal(afterBadPng.feedbackTone, 'error');
  assert.equal(afterBadPng.canvases, 1, 'corrupt PNG rollback restored 3D preview cleanly');
  await shot('dashboard-preview-corrupt-feedback');

  // Verify switching to another model after error works cleanly
  await evaluate('window.__qa.phase = "post-corrupt-switch"');
  const recoverMs = await selectModelViaUi(MODELS[2]); // kujira
  const afterRecover = await previewDom();
  const expKujira = expectedPreviewDomFor(MODELS[2]);
  assert.equal(afterRecover.kindVal, '2.5d');
  assert.equal(afterRecover.modelVal, 'kujira');
  assert.equal(afterRecover.canvases, expKujira.canvases);
  assert.equal(afterRecover.outfits, expKujira.outfits);
  assert.equal(afterRecover.feedbackTone, '');

  const dashTelemetry = await evaluate(`({
    pageErrors: window.__qa.pageErrors,
    consoleErrors: window.__qa.consoleErrors,
    contextsCreated: window.__qa.contextsCreated,
    contextLost: window.__qa.contextLost,
  })`);
  const cdpExceptions = events
    .filter((e) => e.method === 'Runtime.exceptionThrown')
    .map((e) => e.params.exceptionDetails.exception?.description || e.params.exceptionDetails.text);
  assert.deepEqual(cdpExceptions, [], `Dashboard CDP uncaught exceptions: ${cdpExceptions.join(' | ')}`);
  assert.deepEqual(dashTelemetry.pageErrors, [], `Dashboard page errors: ${JSON.stringify(dashTelemetry.pageErrors)}`);
  assert.equal(dashTelemetry.contextLost.filter((e) => e.isMainCanvas).length, 0, 'Preview main canvas lost WebGL context');
  assertNoExternalRequests(events, origin);

  reportSummary.dashboardPreview = {
    uiSwitchTimings,
    rafDuringDocumentHidden350ms: rafDuringHidden,
    hiddenTabDom,
    afterTabRace,
    corruptVrmFeedback: afterBadVrm.feedback,
    corruptPngFeedback: afterBadPng.feedback,
    corruptPngRollbackMs,
    recoveredToKujiraMs: recoverMs,
    webgl: {
      contextsCreated: dashTelemetry.contextsCreated,
      contextLostTotal: dashTelemetry.contextLost.length,
      contextLostMainCanvas: dashTelemetry.contextLost.filter((e) => e.isMainCanvas).length,
    },
    errors: {
      cdpExceptions: cdpExceptions.length,
      pageErrors: dashTelemetry.pageErrors.length,
      consoleErrors: dashTelemetry.consoleErrors.length,
    },
  };

  console.log('DASHBOARD_PREVIEW_QA_SUMMARY=' + JSON.stringify(reportSummary.dashboardPreview));

  if (SHOTS_DIR) {
    await mkdir(SHOTS_DIR, { recursive: true });
    await writeFile(join(SHOTS_DIR, 'metrics.json'), JSON.stringify(reportSummary, null, 2), 'utf8');
  }
});
