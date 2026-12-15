import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { extname, join, relative } from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
export const edge = process.env.ASTRA_TEST_EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const rootDir = fileURLToPath(new URL('../', import.meta.url));
const ui = join(rootDir, 'ui');
const mime = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
};

export async function until(read, label, timeout = 12000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const result = await read();
    if (result) return result;
    await wait(45);
  }
  throw new Error(`Timed out waiting for ${label}`);
}

export async function startBrowser(profile, t) {
  const browser = spawn(edge, [
    '--headless=new', '--no-first-run', '--disable-background-networking', '--disable-component-update',
    '--disable-sync', '--disable-extensions', '--no-proxy-server', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
    '--disable-breakpad', '--noerrdialogs', '--use-angle=swiftshader', '--enable-unsafe-swiftshader',
    '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank',
  ], { windowsHide: true });

  let stderr = '';
  browser.stderr.on('data', (part) => { stderr += part; });
  const browserExit = once(browser, 'exit').catch(() => []);
  let socket;
  let command;
  t.after(async () => {
    // On Windows the first msedge process can exit after handing its temporary
    // profile to a child. Close the browser we connected to, even in that case.
    if (command && socket?.readyState === WebSocket.OPEN) {
      const closed = new Promise(resolve => socket.addEventListener('close', resolve, { once: true }));
      await Promise.race([command('Browser.close').catch(() => {}), wait(1500, null, { ref: false })]);
      await Promise.race([closed, wait(2500, null, { ref: false })]);
    }
    socket?.close();
    await Promise.race([browserExit, wait(1400, null, { ref: false })]);
    if (browser.exitCode === null && browser.signalCode === null) browser.kill();
    await Promise.race([browserExit, wait(2000, null, { ref: false })]);
    if (/^astra-ui-[^\\/]+$/.test(relative(tmpdir(), profile))) {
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
  socket = new WebSocket(targets.find(({ type }) => type === 'page').webSocketDebuggerUrl);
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

export async function openEdge(t, installFixture, shotsDir) {
  if (shotsDir) await mkdir(shotsDir, { recursive: true });
  const server = createServer(async (request, response) => {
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

  const profile = await mkdtemp(join(tmpdir(), 'astra-ui-'));
  const { command, events } = await startBrowser(profile, t);

  async function evaluate(expression) {
    const result = await command('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) {
      throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    }
    return result.result.value;
  }

  async function setViewport(width, height, deviceScaleFactor = 1) {
    await command('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor, mobile: false });
    await wait(60);
  }

  async function navigate(path) {
    await command('Page.navigate', { url: `${origin}/ui/${path}` });
    await until(
      () => evaluate(`location.pathname.endsWith(${JSON.stringify(path.split('?')[0])}) && document.readyState === 'complete'`).catch(() => false),
      path,
    );
  }

  async function shot(name) {
    if (!shotsDir) return;
    await wait(160);
    const { data } = await command('Page.captureScreenshot', { format: 'png' });
    await writeFile(join(shotsDir, `${name}.png`), Buffer.from(data, 'base64'));
  }

  const click = (sel) => evaluate(`document.querySelector(${JSON.stringify(sel)}).click()`);
  const content = (sel) => evaluate(`document.querySelector(${JSON.stringify(sel)}).textContent.trim()`);

  await command('Page.enable');
  await command('Runtime.enable');
  await command('Network.enable');
  await command('Page.addScriptToEvaluateOnNewDocument', { source: `(${installFixture})()` });
  return { command, events, origin, evaluate, setViewport, navigate, shot, click, content };
}
