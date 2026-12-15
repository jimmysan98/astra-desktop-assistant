import assert from 'node:assert/strict';
import { setTimeout as wait } from 'node:timers/promises';
import test from 'node:test';
import { AvatarCues, screenPointToGaze } from '../ui/avatar/avatar_motion.mjs';
import { decodeVisemeFrame, LipsyncController } from '../ui/avatar/lipsync.js';
import { AstraWebSocket, onPywebviewReady } from '../ui/shared/ws_client.mjs';

class MockSocket extends EventTarget {
  static OPEN = 1;
  static sockets = [];

  constructor(url) {
    super();
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    MockSocket.sockets.push(this);
  }

  open() {
    this.readyState = MockSocket.OPEN;
    this.dispatchEvent(new Event('open'));
  }

  message(data) {
    this.dispatchEvent(new MessageEvent('message', {
      data: data instanceof ArrayBuffer || typeof data === 'string' ? data : JSON.stringify(data),
    }));
  }

  send(text) {
    this.sent.push(JSON.parse(text));
  }

  close() {
    this.readyState = 3;
    this.dispatchEvent(new Event('close'));
  }
}

function frame(seq, speaking = true, weights = [0.5, 0.25, 0.125, 1, 0.75, 0.625]) {
  const bytes = new ArrayBuffer(32);
  const view = new DataView(bytes);
  view.setUint8(0, 1);
  view.setUint8(1, 1);
  view.setUint16(2, speaking ? 1 : 0, true);
  view.setUint32(4, seq, true);
  for (const [index, value] of weights.entries()) view.setFloat32(8 + index * 4, value, true);
  return bytes;
}

test('waits for pywebview to populate its initial empty API', (t) => {
  const original = globalThis.window;
  t.after(() => { globalThis.window = original; });
  globalThis.window = new EventTarget();
  window.pywebview = { api: {} };
  const seen = [];
  onPywebviewReady((api) => seen.push(api));
  assert.equal(seen.length, 0);
  window.pywebview.api.get_ws_config = () => {};
  window.dispatchEvent(new Event('pywebviewready'));
  window.dispatchEvent(new Event('pywebviewready'));
  onPywebviewReady((api) => seen.push(api));
  assert.deepEqual(seen, [window.pywebview.api, window.pywebview.api]);
});

test('authenticates before accepting events or commands, then reconnects with fresh config', async (t) => {
  const original = globalThis.WebSocket;
  const states = [];
  const messages = [];
  const binary = [];
  let configs = 0;
  globalThis.WebSocket = MockSocket;
  MockSocket.sockets.length = 0;
  const stream = new AstraWebSocket({
    role: 'dashboard',
    getConfig: async () => ({ url: `ws://127.0.0.1:${2000 + configs}/v1`, token: `fixture-${++configs}` }),
    onState: (state) => states.push(state),
    onMessage: (message) => messages.push(message),
    onBinary: (bytes) => binary.push(bytes),
  });
  t.after(() => {
    stream.stop();
    globalThis.WebSocket = original;
  });

  stream.start();
  stream.start();
  await Promise.resolve();
  const first = MockSocket.sockets[0];
  assert.equal(MockSocket.sockets.length, 1);
  assert.equal(first.binaryType, 'arraybuffer');
  first.open();
  assert.deepEqual(first.sent, [{ v: 1, type: 'auth', role: 'dashboard', token: 'fixture-1' }]);
  assert.equal(stream.send('chat.send', { id: 'a', text: 'Привет', mode: 'chat' }), false);
  first.message({ v: 1, type: 'chat.delta', id: 'a', text: 'лишнее' });
  first.message(frame(8));
  first.message({ v: 2, type: 'ready' });
  assert.deepEqual(messages, []);
  assert.deepEqual(binary, []);
  assert.equal(stream.state, 'connecting');

  first.message({ v: 1, type: 'ready' });
  assert.equal(stream.send('chat.send', { id: 'a', text: 'Привет', mode: 'game' }), true);
  assert.equal(stream.send('turn.cancel', { id: 'a' }), true);
  const packet = { v: 1, type: 'chat.done', id: 'a', text: 'Ответ', cancelled: true };
  first.message('invalid json');
  first.message(packet);
  assert.deepEqual(messages, [packet]);
  assert.deepEqual(first.sent.slice(1), [
    { v: 1, type: 'chat.send', id: 'a', text: 'Привет', mode: 'game' },
    { v: 1, type: 'turn.cancel', id: 'a' },
  ]);

  first.close();
  assert.equal(states.at(-1), 'reconnecting');
  assert.equal(stream.send('turn.cancel', { id: 'a' }), false);
  await wait(300);
  const second = MockSocket.sockets[1];
  assert.notEqual(first.url, second.url);
  second.open();
  second.message({ v: 1, type: 'ready' });
  assert.deepEqual(second.sent, [{ v: 1, type: 'auth', role: 'dashboard', token: 'fixture-2' }]);
  first.message(packet);
  assert.deepEqual(messages, [packet]);
  stream.stop();
  second.close();
  assert.deepEqual(states, ['connecting', 'ready', 'reconnecting', 'connecting', 'ready', 'offline']);
  assert.equal(stream.retryTimer, null);
});

test('avatar receives binary only after authentication and cannot send commands', async (t) => {
  const original = globalThis.WebSocket;
  globalThis.WebSocket = MockSocket;
  MockSocket.sockets.length = 0;
  const received = [];
  const stream = new AstraWebSocket({
    role: 'avatar',
    getConfig: async () => ({ url: 'ws://127.0.0.1:2464/v1', token: 'fixture' }),
    onBinary: (bytes) => received.push(bytes),
  });
  t.after(() => {
    stream.stop();
    globalThis.WebSocket = original;
  });
  stream.start();
  await Promise.resolve();
  const socket = MockSocket.sockets[0];
  const bytes = frame(19);
  socket.open();
  socket.message(bytes);
  socket.message({ v: 1, type: 'ready' });
  socket.message(bytes);
  assert.deepEqual(socket.sent, [{ v: 1, type: 'auth', role: 'avatar', token: 'fixture' }]);
  assert.deepEqual(received, [bytes]);
  assert.equal(stream.send('turn.cancel', { id: 'r1' }), false);
});

test('rejects an off-device URL before opening a socket', async (t) => {
  const previous = globalThis.WebSocket;
  globalThis.WebSocket = MockSocket;
  MockSocket.sockets.length = 0;
  const stream = new AstraWebSocket({
    role: 'dashboard',
    getConfig: async () => ({ url: 'ws://example.invalid:2464/v1', token: 'fixture' }),
  });
  t.after(() => {
    stream.stop();
    globalThis.WebSocket = previous;
  });
  stream.start();
  await Promise.resolve();
  assert.equal(stream.state, 'reconnecting');
  assert.deepEqual(MockSocket.sockets, []);
});

test('decodes the exact little-endian viseme frame and rejects invalid layouts', () => {
  const expected = { speaking: true, seq: 0x04030201, rms: 0.5, aa: 0.25, ih: 0.125, ou: 1, ee: 0.75, oh: 0.625 };
  const data = frame(expected.seq);
  assert.deepEqual([...new Uint8Array(data, 0, 8)], [1, 1, 1, 0, 1, 2, 3, 4]);
  assert.deepEqual(decodeVisemeFrame(data), expected);
  assert.equal(decodeVisemeFrame(frame(2, false)).speaking, false);
  assert.equal(decodeVisemeFrame(new ArrayBuffer(31)), null);
  assert.equal(decodeVisemeFrame(new ArrayBuffer(33)), null);
  assert.equal(decodeVisemeFrame(new Uint8Array(32)), null);
  assert.equal(decodeVisemeFrame(frame(3, true, [0, 1, NaN, 0, 0, 0])), null);
  assert.equal(decodeVisemeFrame(frame(3, true, [0, 1, Infinity, 0, 0, 0])), null);
  assert.equal(decodeVisemeFrame(frame(3, true, [0, 3, -1, 0, 0, 0])).aa, 1);
  const invalid = new Uint8Array(data);
  invalid[0] = 2;
  assert.equal(decodeVisemeFrame(data), null);
  invalid[0] = 1;
  invalid[1] = 2;
  assert.equal(decodeVisemeFrame(data), null);
});

test('viseme playback tracks five channels, rolls over, and fades on silence and packet loss', () => {
  const lips = new LipsyncController();
  lips.receive(frame(0xffffffff), 10);
  lips.update(0.2, 10);
  const applied = {};
  lips.applyToVRM({ expressionManager: { setValue: (name, value) => { applied[name] = value; } } });
  assert.deepEqual(Object.keys(applied), ['aa', 'ih', 'ou', 'ee', 'oh']);
  assert.ok(Object.values(applied).every((weight) => weight > 0.1));
  assert.ok(lips.currentRMS > 0.45);

  lips.receive(frame(0, false), 20);
  lips.receive(frame(0xfffffffe), 21);
  lips.receive(frame(0), 22);
  lips.update(0.3, 25);
  assert.ok(Object.values(lips.getWeights()).every((weight) => weight < 0.01));
  lips.receive(frame(1), 30);
  lips.update(0.2, 31);
  assert.ok(lips.getWeights().ou > 0.98);
  lips.update(0.4, 250);
  assert.ok(lips.getWeights().ou < 0.01);
  lips.resetStream();
  lips.receive(frame(0xfffffffe), 260);
  lips.update(0.2, 261);
  assert.ok(lips.getWeights().ou > 0.98);
});

test('global cursor coordinates map to the overlay at high DPI, including a negative monitor origin', () => {
  const viewport = { screenX: -500, screenY: 50 };
  const rect = { left: 0, top: 0, width: 300, height: 220 };
  assert.deepEqual(screenPointToGaze({ x: -525, y: 240 }, viewport, rect, 1.5), { x: 0, y: 0 });
  assert.deepEqual(screenPointToGaze({ x: 400, y: -60 }, viewport, rect, 1.5), { x: 1, y: 1 });
});

test('native emotion cues, surprise fallback and wave act on the VRM expression and bone interfaces', () => {
  const weights = {};
  const arm = { rotation: { z: -1.25, clone() { return { ...this }; } } };
  const forearm = { rotation: { z: 0.1, clone() { return { ...this }; } } };
  const hand = { rotation: { z: 0, clone() { return { ...this }; } } };
  const bones = { rightUpperArm: arm, rightLowerArm: forearm, rightHand: hand };
  const cues = new AvatarCues({
    expressionManager: { getExpression: () => null, setValue: (name, weight) => { weights[name] = weight; } },
    humanoid: { getNormalizedBoneNode: (name) => bones[name] },
  });
  for (const [index, emotion] of ['happy', 'sad', 'angry', 'neutral'].entries()) {
    cues.receive({ emotion }, index * 1000);
    cues.update(0.5, index * 1000 + 500);
    assert.ok(weights[emotion] > 0.99);
  }
  cues.receive({ emotion: 'surprised', gesture: 'wave' }, 5000);
  cues.update(0.4, 5300);
  assert.ok(cues.surpriseMouth > 0.4);
  assert.ok(arm.rotation.z > -0.5);
  assert.ok(forearm.rotation.z > 1);
  cues.update(0.8, 7710);
  assert.equal(arm.rotation.z, -1.25);
  assert.equal(forearm.rotation.z, 0.1);
  assert.equal(hand.rotation.z, 0);
  assert.ok(cues.surpriseMouth < 0.01);
});
