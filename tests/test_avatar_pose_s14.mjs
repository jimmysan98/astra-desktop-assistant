import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { extname, join, relative } from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const edge = process.env.ASTRA_TEST_EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const ui = fileURLToPath(new URL('../ui/', import.meta.url));
const hasWhite = existsSync(join(ui,'avatar/assets/models/White_Haired_Girl.vrm'));
const mime = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml' };

async function until(read, label, timeout = 12000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const result = await read();
    if (result) return result;
    await wait(45);
  }
  throw new Error(`Timed out waiting for ${label}`);
}

async function startBrowser(profile, t) {
  const browser = spawn(edge, [
    '--headless=new', '--no-first-run', '--disable-background-networking', '--disable-component-update',
    '--disable-sync', '--disable-extensions', '--no-proxy-server', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
    '--disable-breakpad', '--noerrdialogs', '--use-angle=swiftshader', '--enable-unsafe-swiftshader',
    '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank',
  ], { windowsHide: true });

  let stderr = '';
  browser.stderr.on('data', (part) => { stderr += part; });
  const browserExit = once(browser, 'exit').catch(() => []);
  let command;
  t.after(async () => {
    if (command && browser.exitCode === null) {
      await Promise.race([command('Browser.close').catch(() => {}), wait(800)]);
    }
    await Promise.race([browserExit, wait(1400)]);
    if (browser.exitCode === null && browser.signalCode === null) browser.kill();
    await Promise.race([browserExit, wait(2000)]);
    if (/^astra-avatar-pose-[^\\/]+$/.test(relative(tmpdir(), profile))) {
      await rm(profile, { recursive: true, force: true, maxRetries: 4, retryDelay: 150 });
    }
  });
  let port;
  try {
    port = await until(async () => {
      const active = await readFile(join(profile, 'DevToolsActivePort'), 'utf8').catch(() => '');
      return active.split(/\r?\n/)[0] || /DevTools listening on ws:\/\/127\.0\.0\.1:(\d+)/.exec(stderr)?.[1];
    }, 'Edge DevTools');
  } catch (error) {
    throw new Error(`${error.message} (Edge exit ${browser.exitCode}): ${stderr.slice(-1200)}`);
  }
  const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const socket = new WebSocket(targets.find(({ type }) => type === 'page').webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.addEventListener('open', resolve, { once: true });
    socket.addEventListener('error', reject, { once: true });
  });

  let seq = 0;
  const requests = new Map();
  const events = [];
  socket.addEventListener('message', ({ data }) => {
    const message = JSON.parse(data);
    if (!message.id) {
      events.push(message);
      return;
    }
    const resolve = requests.get(message.id);
    requests.delete(message.id);
    resolve?.(message);
  });
  socket.addEventListener('close', () => {
    for (const resolve of requests.values()) resolve({ error: { message: 'Browser closed' } });
    requests.clear();
  });
  command = async (method, params = {}) => {
    const id = ++seq;
    const message = await new Promise((resolve) => {
      requests.set(id, resolve);
      socket.send(JSON.stringify({ id, method, params }));
    });
    if (message.error) throw Error(`${method}: ${message.error.message}`);
    return message.result;
  };
  return { command, events };
}

test('Frame local 3D and Kujira avatars in isolated Edge', { skip: !existsSync(edge), timeout: 90000 }, async (t) => {
  const server = createServer(async (request, response) => {
    if (request.url === '/ui/avatar/test.html') {
      response.writeHead(200, { 'content-type': 'text/html' });
      return response.end(`<!doctype html><style>
        html,body {margin:0;background:#333347;overflow:hidden}
        main {position:relative;width:410px;height:570px} canvas {width:100%;height:100%}
        </style>
        <script type="importmap">{"imports":{"three":"../vendor/three.module.js","three/addons/":"../vendor/","@pixiv/three-vrm":"../vendor/three-vrm.module.js"}}</script>
        <main><canvas></canvas></main>`);
    }
    const file = join(ui, new URL(request.url, 'http://127.0.0.1').pathname.replace(/^\/ui\//, ''));
    if (relative(ui, file).startsWith('..')) return response.writeHead(403).end();
    try {
      response.writeHead(200, { 'content-type': mime[extname(file)] || 'application/octet-stream' }).end(await readFile(file));
    } catch {
      if (response.headersSent) response.end();
      else response.writeHead(404).end();
    }
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = `http://127.0.0.1:${server.address().port}`;
  t.after(() => {
    server.closeAllConnections();
    server.close();
  });
  const profile = await mkdtemp(join(tmpdir(), 'astra-avatar-pose-'));
  const { command, events } = await startBrowser(profile, t);

  async function evaluate(expression) {
    const result = await command('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result.value;
  }
  async function navigate(path) {
    await command('Page.navigate', { url: `${origin}/ui/${path}` });
    await until(() => evaluate(`location.pathname.endsWith(${JSON.stringify(path.split('?')[0])}) && document.readyState === 'complete'`).catch(() => false), path);
  }

  await command('Page.enable');
  await command('Emulation.setDeviceMetricsOverride', { width: 410, height: 570, deviceScaleFactor: 1, mobile: false });
  await navigate('avatar/test.html');
  await evaluate('(' + prepareScene.toString() + ')()');

  async function inspect(expr) {
    const metrics = await evaluate(expr);
    console.log(expr, JSON.stringify(metrics));
    if (process.env.ASTRA_POSE_IMAGES) {
      const shot = await command('Page.captureScreenshot');
      console.log('IMAGE:' + shot.data);
    }
    return metrics;
  }

  for (const name of hasWhite ? ['White_Haired_Girl'] : []) {
    console.log(name, JSON.stringify(await evaluate('openModel(' + JSON.stringify(name) + ')')));
    await inspect("frame('sitting')");
    await evaluate("viewer.renderer.setPixelRatio(1.25);viewer.options.maxPixelRatio=1.25;Object.defineProperty(window, 'devicePixelRatio',{value:1.25,configurable:true});null");
    await inspect("frame('sitting', 147)");
    await inspect("frame('sitting', 500)");
    await evaluate("viewer.dispose()");
  }

  // Verify 2.5D layered parallax renderer, 32-byte <BBHI6f lipsync, AvatarCues, sitting pose, and clean dispose()
  const p25d = await evaluate(`(async () => {
    const { LivLivViewer } = await import('./livliv_viewer.mjs');
    const { AvatarCues } = await import('./avatar_motion.mjs');
    const { LipsyncController } = await import('./lipsync.js');
    const canvas = document.querySelector('canvas');
    const viewer = new LivLivViewer(canvas);
    const vrm = await viewer.loadModel();
    const cues = new AvatarCues(vrm);
    const lipsync = new LipsyncController();
    const standingFeet = viewer.feetRatio;
    viewer.setPose('sitting');
    const sittingFeet = viewer.feetRatio;
    viewer.lookAtTarget.position.set(0.6, 1.55, 2);
    cues.receive({ emotion: 'happy', gesture: 'wave' }, performance.now());
    const buf = new ArrayBuffer(32);
    const dv = new DataView(buf);
    dv.setUint8(0, 1); dv.setUint8(1, 1); dv.setUint16(2, 1, true); dv.setUint32(4, 1, true);
    [0.8, 0.9, 0.3, 0.2, 0.4, 0.5].forEach((v, i) => dv.setFloat32(8 + i * 4, v, true));
    lipsync.receive(buf, performance.now());
    lipsync.update(0.15, performance.now() + 20);
    cues.update(0.15, performance.now() + 20);
    lipsync.applyToVRM(vrm, cues.surpriseMouth);
    viewer.render(0.05, cues);
    const surface = document.querySelector('.portrait25d-canvas');
    const ctx = surface.getContext('2d');
    const cornerAlpha = ctx.getImageData(0, 0, 1, 1).data[3];
    const centerPixels = ctx.getImageData(Math.floor(surface.width * 0.3), Math.floor(surface.height * 0.2), Math.floor(surface.width * 0.4), Math.floor(surface.height * 0.4)).data;
    let nonZero = 0;
    for (let i = 3; i < centerPixels.length; i += 4) if (centerPixels[i] > 20) nonZero++;
    const aaWeight = vrm.expressionManager.getValue('aa');
    viewer.dispose();
    const cleaned = !document.querySelector('.portrait25d-canvas') && canvas.style.visibility !== 'hidden';
    return { kind: viewer.kind, standingFeet, sittingFeet, cornerAlpha, nonZero, aaWeight, cleaned };
  })()`);
  assert.equal(p25d.kind, '2.5d');
  assert.equal(p25d.standingFeet, 0.97);
  assert.equal(p25d.sittingFeet, 0.64);
  assert.equal(p25d.cornerAlpha, 0);
  assert.ok(p25d.nonZero > 500, '2.5D portrait should render visible pixels');
  assert.ok(p25d.aaWeight > 0.5, '2.5D portrait should receive 32-byte lipsync viseme aa');
  assert.equal(p25d.cleaned, true);

  // Verify local custom VRM ArrayBuffer loading & corrupted buffer rejection
  const customVrmCheck = await evaluate(`(async () => {
    const { VRMViewer } = await import('./vrm_viewer.js');
    const canvas = document.querySelector('canvas');
    const viewer = new VRMViewer(canvas);
    let rejectedCorrupt = false;
    try {
      await viewer.loadBuffer(new Uint8Array([1, 2, 3, 4]).buffer);
    } catch {
      rejectedCorrupt = true;
    }
    if (!${hasWhite}) { viewer.dispose(); return { rejectedCorrupt, ok:null }; }
    const resp = await fetch('./assets/models/White_Haired_Girl.vrm');
    const buf = await resp.arrayBuffer();
    const vrm = await viewer.loadBuffer(buf);
    const ok = Boolean(vrm?.humanoid);
    viewer.dispose();
    return { rejectedCorrupt, ok };
  })()`);
  assert.equal(customVrmCheck.rejectedCorrupt, true);
  assert.equal(customVrmCheck.ok, hasWhite ? true : null);
});

test('validateVrmBuffer and validateImageBuffer enforce GLB v2 + VRM + no-remote-URI rules', async () => {
  const { validateVrmBuffer, validateImageBuffer } = await import('../ui/avatar/character.mjs');
  const buildGlb = (jsonObj, version = 2, magic = 0x46546c67) => {
    const raw = new TextEncoder().encode(JSON.stringify(jsonObj));
    const pad = (4 - (raw.length % 4)) % 4;
    const chunkLen = raw.length + pad;
    const total = 20 + chunkLen;
    const buf = new ArrayBuffer(total);
    const dv = new DataView(buf);
    dv.setUint32(0, magic, true);
    dv.setUint32(4, version, true);
    dv.setUint32(8, total, true);
    dv.setUint32(12, chunkLen, true);
    dv.setUint32(16, 0x4e4f534a, true);
    const out = new Uint8Array(buf);
    out.set(raw, 20);
    for (let i = 0; i < pad; i++) out[20 + raw.length + i] = 0x20;
    return buf;
  };

  // Bundled local VRM assets must pass validation
  for (const fname of hasWhite ? ['White_Haired_Girl.vrm'] : []) {
    const fileBytes = await readFile(join(ui, 'avatar/assets/models', fname));
    const meta = validateVrmBuffer(fileBytes);
    assert.ok(['0.0', '1.0'].includes(meta.version));
    assert.ok(meta.title.length > 0);
  }

  // Valid minimal VRM 1.0 passes
  const valid1 = buildGlb({
    asset: { version: '2.0' },
    extensions: { VRMC_vrm: { meta: { name: 'Custom Astra' }, humanoid: { humanBones: { hips: { node: 0 } } } } },
  });
  const meta1 = validateVrmBuffer(valid1);
  assert.equal(meta1.version, '1.0');
  assert.equal(meta1.title, 'Custom Astra');

  // Invalid magic, version, missing VRM, missing humanoid, and external URIs must throw
  assert.throws(() => validateVrmBuffer(buildGlb({}, 2, 0x11223344)));
  assert.throws(() => validateVrmBuffer(buildGlb({ extensions: { VRM: { humanoid: { humanBones: [{}] } } } }, 1)));
  assert.throws(() => validateVrmBuffer(buildGlb({ asset: { version: '2.0' } })));
  assert.throws(() => validateVrmBuffer(buildGlb({ extensions: { VRMC_vrm: { meta: { name: 'NoBones' } } } })));
  assert.throws(() => validateVrmBuffer(buildGlb({
    extensions: { VRMC_vrm: { humanoid: { humanBones: { hips: { node: 0 } } } } },
    images: [{ uri: 'https://evil.invalid/tex.png' }],
  })));
  assert.throws(() => validateVrmBuffer(buildGlb({
    extensions: { VRMC_vrm: { humanoid: { humanBones: { hips: { node: 0 } } } } },
    buffers: [{ uri: 'http://evil.invalid/data.bin' }],
  })));
  assert.throws(() => validateVrmBuffer(buildGlb({
    extensions: { VRMC_vrm: { humanoid: { humanBones: { hips: { node: 0 } } } } },
    images: [{ uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=' }],
  })));

  // Image header validation for 2.5D mode
  assert.equal(validateImageBuffer(new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 0])).mime, 'image/png');
  assert.equal(validateImageBuffer(new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0, 0, 0, 0, 0, 0, 0, 0])).mime, 'image/jpeg');
  assert.equal(validateImageBuffer(new Uint8Array([0x52, 0x49, 0x46, 0x46, 0, 0, 0, 0, 0x57, 0x45, 0x42, 0x50])).mime, 'image/webp');
  assert.throws(() => validateImageBuffer(new TextEncoder().encode('<svg onload=alert(1)></svg>')));
});

// Runs in a local fixture without the application bridge, settings, or a user profile.
async function prepareScene() {
  const { VRMViewer } = await import('./vrm_viewer.js');
  const { AvatarCues } = await import('./avatar_motion.mjs');
  const { Box3, Vector3 } = await import('three');
  const canvas = document.querySelector('canvas');
  const bone = name => viewer.vrm.humanoid.getNormalizedBoneNode(name);
  const position = name => bone(name)?.getWorldPosition(new Vector3());
  window.cloth = () => {
    const points = [];
    for (const { bone } of viewer.vrm.springBoneManager.joints) {
      if (!/skirt/i.test(bone.name) || /coat/i.test(bone.name)) continue;
      const w = bone.getWorldPosition(new Vector3()), end = bone.children[0]?.getWorldPosition(new Vector3());
      points.push([bone.name,bone.parent?.name, ...[w,end].map(x=>x?.toArray().map(x=> +x.toFixed(3))),bone.rotation.toArray().slice(0,3).map(x=>+x.toFixed(2))]);
    }
    return JSON.stringify(points);
  };
  window.openModel = async (name) => {
    window.viewer = new VRMViewer(canvas);
    const vrm = await viewer.loadModel('./assets/models/' + name + '.vrm');
    window.cues = new AvatarCues(vrm);
    for (let i=0; i<45; i++) viewer.vrm.update?.(1/60);
    viewer.render(1 / 60, cues);
    if (!vrm.humanoid) return;
    const nodes = ['hips', 'leftEye', 'head', 'rightUpperArm', 'rightLowerArm', 'rightHand', 'rightUpperLeg', 'rightLowerLeg', 'rightFoot'];
    return [new Box3().setFromObject(vrm.scene, true), cues.surpriseName];
  };
  window.frame = (pose, wave = null, width = 410, height = 570) => {
    const now = performance.now();
    canvas.parentElement.style.width = width + 'px';
    canvas.parentElement.style.height = height + 'px';
    viewer.setPose?.(pose);
    viewer.resize();
    cues.receive({gesture:'wave', emotion:wave !== null ? 'surprised':'neutral'}, now - (wave ?? 1800));
    cues.update(0.4, now);
    viewer.vrm.expressionManager?.setValue('aa', cues.surpriseMouth);
    viewer.render(1 / 60, cues);
    for (const {bone} of viewer.vrm.springBoneManager.joints) {
      if (!/skirt/i.test(bone.name) || /coat/i.test(bone.name) || /skirt/i.test(bone.parent.name)) continue;
      if (/^hips$/i.test(bone.parent.name) && bone.position.z < 0) {
        bone.rotation.set(.64*Math.sqrt(-bone.position.z/bone.position.length()),0,0);
        bone.updateMatrix();
      }
    }
    for (const side of ['left','right']){
      if (side === 'right' && wave !== null) continue;
      const hand = bone(side+'Hand');
      hand.rotation.x = -1.45;
    }
    viewer.vrm.humanoid.update();
    viewer.renderer.render(viewer.scene, viewer.camera);
    if (viewer.svg) return [viewer.svg.getBoundingClientRect().bottom, viewer.parts.wave.getAttribute('visibility')];
    const gl = viewer.renderer.getContext();
    const pixels = new Uint8Array(4*width*height);
    gl.readPixels(0, 0, width, height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
    let left = width, right = 0, top = height, bottom = 0;
    for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
      if (pixels[4*((height-1-y)*width+x)+3] < 12) continue;
      left = Math.min(left, x); right = Math.max(right, x); top = Math.min(top, y); bottom = Math.max(bottom, y);
    }
    const points = {};
    for (const name of ['leftEye', 'head', 'rightUpperArm', 'rightLowerArm', 'rightHand', 'rightUpperLeg', 'rightLowerLeg', 'rightFoot']) {
      const p = position(name);
      if (!p) continue;
      const z = p.z;
      p.project(viewer.camera);
      points[name] = [Math.round((1+p.x)*width/2), Math.round((1-p.y)*height/2), +z.toFixed(3)];
    }
    return {left, right, top, bottom, feet:viewer.feetRatio, points};
  };
}
