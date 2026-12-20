import { icon } from './home_ui.mjs';

const KEY = 'astra_chat_history_v1';
const CHAT_LIMIT = 40;
const MESSAGE_LIMIT = 120;
const SENDERS = new Set(['user', 'astra', 'jarvis']);
const VALID_TURN = /^[a-zA-Z0-9_-]{1,128}$/;
const get = (id) => document.getElementById(id);

export function safeSources(items) {
  if (!Array.isArray(items)) return [];
  const sources = new Map();
  for (const item of items) {
    if (sources.size >= 12) break;
    if (typeof item?.url !== 'string') continue;
    try {
      const url = new URL(item.url);
      if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || sources.has(url.href)) continue;
      sources.set(url.href, {
        url: url.href,
        title: typeof item.title === 'string' && item.title.trim().slice(0, 160) || url.hostname,
        snippet: typeof item.snippet === 'string' ? item.snippet.slice(0, 460) : '',
      });
    } catch {
      // A malformed link does not belong in the conversation.
    }
  }
  return [...sources.values()];
}

function load() {
  try {
    const data = JSON.parse(localStorage.getItem(KEY));
    if (!Array.isArray(data)) return [];
    return data.slice(0, CHAT_LIMIT).flatMap((chat) => {
      if (typeof chat?.id !== 'string' || typeof chat.title !== 'string' || !Array.isArray(chat.messages)) return [];
      const messages = chat.messages.slice(-MESSAGE_LIMIT).flatMap((message) => {
        if (!SENDERS.has(message?.sender) || typeof message.text !== 'string') return [];
        return [{
          sender: message.sender,
          text: message.text,
          status: typeof message.status === 'string' ? message.status : '',
          sources: safeSources(message.sources),
          pair: typeof message.pair === 'string' && VALID_TURN.test(message.pair) ? message.pair : undefined,
          scope: ['game', 'user'].includes(message.scope) ? message.scope : undefined,
        }];
      });
      return messages.length ? [{ id: chat.id, title: chat.title, messages }] : [];
    });
  } catch {
    return [];
  }
}

function excerpt(text, length) {
  const chars = Array.from(text.trim());
  if (chars.length <= length) return text.trim();
  const tail = Math.floor(length / 3);
  return chars.slice(0, length - tail - 1).join('') + '…' + chars.slice(-tail).join('');
}

export function conversationHistory(thread) {
  // A turn can finish after another one has started. Never pair by position.
  const questions = new Map();
  const pairs = [];
  for (const message of thread?.messages || []) {
    if (message.localPreview || !message.pair || !message.text.trim()) continue;
    if (message.sender === 'user') {
      questions.set(message.pair, message.text);
    } else if (message.scope && !message.status && questions.has(message.pair)) {
      pairs.push({ scope: message.scope, question: excerpt(questions.get(message.pair), 1400),
        answer: excerpt(message.text, 2300) });
      questions.delete(message.pair);
    }
  }
  const count = { user: 0, game: 0 };
  return pairs.reverse().filter(pair => ++count[pair.scope] <= 8).reverse();
}

function titleFrom(text) {
  const normalized = text.trim().replace(/\s+/g, ' ');
  const query = normalized.replace(/^найди (?:в интернете|файл)\s+/iu, '');
  const title = query.charAt(0).toLocaleUpperCase('ru-RU') + query.slice(1);
  return title.length > 52 ? `${title.slice(0, 51).trimEnd()}…` : title;
}

const searchKey = text => text.toLowerCase().replaceAll('ё', 'е').replace(/\s+/g, ' ').trim();

export function createChatArchive(onSelect, onStorageError, onRemove, onMatch) {
  const shell = get('home-shell');
  const historyToggle = get('chat-history-toggle');
  const rail = get('chat-threads');
  const threadList = get('chat-thread-list');
  const search = get('chat-search');
  const last = get('btn-last-chat');
  const threads = load();
  let active = null;
  let storageError = false;

  function setHistoryOpen(open) {
    shell.dataset.historyOpen = String(open);
    historyToggle.setAttribute('aria-expanded', String(open));
    rail.hidden = !open;
  }

  function select(thread) {
    if (active === thread && thread) return;
    active = thread;
    if (thread) setHistoryOpen(true);
    renderList();
    onSelect();
  }

  function renderList() {
    const query = searchKey(search.value);
    const rows = [];
    for (const thread of threads) {
      let snippet = '';
      if (query && !searchKey(thread.title).includes(query)) {
        const match = thread.messages.findLast(message => searchKey(message.text).includes(query));
        if (!match) continue;
        const text = match.text.replace(/\s+/g, ' ').trim();
        const start = Math.max(0, searchKey(text).indexOf(query) - 5);
        snippet = (start ? '…' : '') + text.slice(start, start + 90);
      }
      const item = document.createElement('li');
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'thread-button';
      button.dataset.threadId = thread.id;
      if (thread === active) button.setAttribute('aria-current', 'true');
      const label = document.createElement('span');
      label.textContent = thread.title;
      if (snippet) {
        const preview = document.createElement('small');
        preview.className = 'thread-match';
        preview.textContent = snippet;
        label.append(preview);
      }
      button.title = snippet || thread.title;
      button.append(icon('chat'), label);
      item.append(button);
      rows.push(item);
    }
    threadList.replaceChildren(...rows);
    const empty = get('chat-threads-empty');
    empty.hidden = rows.length > 0;
    empty.textContent = query ? 'Ничего не найдено.' : 'Здесь появятся ваши чаты.';
    last.hidden = threads.length === 0;
  }

  function persist() {
    try {
      // A local preview can quote private screen text. Keep it in this window only.
      localStorage.setItem(KEY, JSON.stringify(threads, (key, value) =>
        value?.localPreview ? { sender: value.sender, text: value.sender === 'user' ?
          'Управление ПК' : 'Локальный просмотр завершён.' } : value));
      storageError = false;
    } catch {
      if (!storageError) onStorageError('Не удалось записать новые сообщения в локальную историю.');
      storageError = true;
    }
  }

  search.addEventListener('input', renderList);
  threadList.addEventListener('click', (event) => {
    const button = event.target.closest('[data-thread-id]');
    if (!button) return;
    const thread = threads.find(({ id }) => id === button.dataset.threadId);
    if (thread) {
      select(thread);
      const query = searchKey(search.value);
      if (query) onMatch?.(thread.messages.findLast(message => searchKey(message.text).includes(query)));
      Array.from(threadList.querySelectorAll('button')).find((item) => item.dataset.threadId === thread.id)?.focus();
    }
  });
  historyToggle.addEventListener('click', () => setHistoryOpen(rail.hidden));
  get('btn-new-chat').addEventListener('click', () => {
    search.value = '';
    select(null);
    get('chat-input-text').focus();
  });
  last.addEventListener('click', () => {
    if (threads[0]) select(threads[0]);
    get('chat-input-text').focus();
  });
  renderList();

  return {
    get active() { return active; },
    ensure() {
      active ??= { id: crypto.randomUUID(), title: 'Чат с Астрой', messages: [] };
      return active;
    },
    append(thread, sender, text, status = '', localPreview = false) {
      const first = !thread.messages.length;
      const message = { sender, text, status, sources: [] };
      if (localPreview) message.localPreview = true;
      thread.messages.push(message);
      if (thread.messages.length > MESSAGE_LIMIT) thread.messages.shift();
      if (first || sender === 'user') {
        if (thread.title === 'Чат с Астрой' && sender === 'user') thread.title = localPreview ? 'Управление ПК' : titleFrom(text);
        const index = threads.indexOf(thread);
        if (index >= 0) threads.splice(index, 1);
        threads.unshift(thread);
        if (threads.length > CHAT_LIMIT) {
          const oldest = threads.pop();
          onRemove?.(oldest);
        }
        if (first && thread === active) setHistoryOpen(true);
        renderList();
      }
      return message;
    },
    removeActive() {
      const index = threads.indexOf(active);
      const removed = index >= 0 ? threads.splice(index, 1)[0] : null;
      select(null);
      persist();
      if (removed) onRemove?.(removed);
    },
    persist,
    refreshSearch() { if (search.value) renderList(); },
  };
}
