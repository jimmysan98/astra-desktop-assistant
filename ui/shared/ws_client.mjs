const VERSION = 1;
const CONNECT_TIMEOUT_MS = 8000;
const INITIAL_RETRY_MS = 250;
const MAX_RETRY_MS = 5000;
const LOOPBACK_HOSTS = new Set(['127.0.0.1', '[::1]', 'localhost']);

export function onPywebviewReady(callback) {
  const api = window.pywebview?.api;
  if (api && Object.keys(api).length) {
    callback(api);
  } else {
    window.addEventListener('pywebviewready', () => callback(window.pywebview?.api), { once: true });
  }
}

export class AstraWebSocket {
  constructor({ role, getConfig, onMessage, onBinary, onState }) {
    this.role = role;
    this.getConfig = getConfig;
    this.onMessage = onMessage;
    this.onBinary = onBinary;
    this.onState = onState;
    this.connection = null;
    this.retryTimer = null;
    this.retryDelay = INITIAL_RETRY_MS;
    this.running = false;
    this.state = 'offline';
  }

  start() {
    if (this.running) return;
    this.running = true;
    this.connect();
  }

  stop() {
    this.running = false;
    clearTimeout(this.retryTimer);
    this.retryTimer = null;
    this.retryDelay = INITIAL_RETRY_MS;
    this.release(this.connection);
    this.setState('offline');
  }

  setState(state) {
    if (state === this.state) return;
    this.state = state;
    this.onState?.(state);
  }

  async connect() {
    const connection = { socket: null, timer: null };
    this.connection = connection;
    this.setState('connecting');
    connection.timer = setTimeout(() => this.reconnect(connection), CONNECT_TIMEOUT_MS);

    try {
      const config = await this.getConfig();
      if (this.connection !== connection) return;

      const url = new URL(config.url);
      if (url.protocol !== 'ws:' || !LOOPBACK_HOSTS.has(url.hostname) || url.pathname !== '/v1' ||
          url.search || url.hash || url.username || url.password || typeof config.token !== 'string' || !config.token) {
        throw new Error('Invalid local WebSocket configuration');
      }

      const socket = new WebSocket(url.href);
      connection.socket = socket;
      socket.binaryType = 'arraybuffer';
      socket.addEventListener('open', () => {
        if (this.connection !== connection) return;
        try {
          socket.send(JSON.stringify({ v: VERSION, type: 'auth', role: this.role, token: config.token }));
        } catch {
          this.reconnect(connection);
        }
      });
      socket.addEventListener('message', (event) => this.receive(connection, event.data));
      socket.addEventListener('error', () => this.reconnect(connection));
      socket.addEventListener('close', () => this.reconnect(connection));
    } catch {
      this.reconnect(connection);
    }
  }

  receive(connection, data) {
    if (this.connection !== connection) return;
    if (data instanceof ArrayBuffer) {
      if (this.state === 'ready') this.onBinary?.(data);
      return;
    }
    if (typeof data !== 'string') return;

    let message;
    try {
      message = JSON.parse(data);
    } catch {
      return;
    }
    if (message?.v !== VERSION || typeof message.type !== 'string') return;
    if (this.state === 'ready') {
      this.onMessage?.(message);
    } else if (message.type === 'ready') {
      clearTimeout(connection.timer);
      this.retryDelay = INITIAL_RETRY_MS;
      this.setState('ready');
    } else if (message.type === 'error') {
      this.onMessage?.(message);
      this.reconnect(connection);
    }
  }

  send(type, fields) {
    const connection = this.connection;
    const socket = connection?.socket;
    if (this.role !== 'dashboard' || this.state !== 'ready' || socket?.readyState !== WebSocket.OPEN) return false;
    try {
      socket.send(JSON.stringify({ v: VERSION, type, ...fields }));
      return true;
    } catch {
      this.reconnect(connection);
      return false;
    }
  }

  release(connection) {
    if (!connection) return;
    this.connection = null;
    clearTimeout(connection.timer);
    connection.socket?.close();
  }

  reconnect(connection) {
    if (this.connection !== connection) return;
    this.release(connection);
    if (!this.running) return;
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      this.connect();
    }, this.retryDelay);
    this.retryDelay = Math.min(this.retryDelay * 2, MAX_RETRY_MS);
    this.setState('reconnecting');
  }
}
