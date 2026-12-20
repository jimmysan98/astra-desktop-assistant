import assert from 'node:assert/strict';
import test from 'node:test';
import { edge, openEdge, until } from './dashboard_edge.mjs';
import { existsSync } from 'node:fs';

function fixture() {
  window.WebSocket = class extends EventTarget {
    static OPEN = 1;
    constructor() {
      super();
      window.ws = this;
      this.readyState = 1;
      setTimeout(() => this.dispatchEvent(new Event('open')), 30);
    }
    send(data) { if (JSON.parse(data).type === 'auth') this.receive({type:'ready'}); }
    receive(event) { this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify({v:1,...event})})); }
    close() {}
  };
  window.pywebview = {api:{
    get_ws_config: async () => ({url:'ws://127.0.0.1:12345/v1', token:'test'}),
    new_conversation: async (_, id) => { window.chatId = id; return true; },
    prepare_chat_file: async (name, data) => ({token:'file1', name, text:atob(data)}),
    screen_preview: async token => ({token, name:'Авто.jpg', text:'Private screen text'}),
    capture_chat_screen: async () => ({token:'screen1', name:'Снимок.jpg', text:'123', image:'AAAA'}),
    send_chat_files: async (...args) => { window.sentFiles = args; return {queued:true}; },
  }};
}

test('Drop, preview, paste, screenshot and send to the selected chat', {skip: !existsSync(edge)}, async t => {
  const {evaluate, navigate, click, content, setViewport, shot} = await openEdge(t, fixture, process.env.ASTRA_UI_SHOTS);
  await setViewport(940, 620);
  await navigate('dashboard/dashboard.html');
  await until(() => evaluate('!document.querySelector("#btn-send-chat").disabled'), 'ready');
  await evaluate(`{
    const dataTransfer = new DataTransfer();
    dataTransfer.items.add(new File(['<b>unique-text</b>'],'notes.txt'));
    document.querySelector('.conversation-main').dispatchEvent(new DragEvent('drop',{dataTransfer}));
  }`);
  await until(() => evaluate('document.querySelectorAll("#chat-files .file-card").length===1'), 'file preview');
  await click('#chat-files button');
  assert.equal(await content('#file-preview pre'), '<b>unique-text</b>');
  assert.equal(await evaluate('document.querySelector("#file-preview pre b")'), null);
  await click('#file-preview button');
  await click('#composer-tools-toggle');
  await shot('chat-attachments');
  await click('#attach-screen');
  await until(() => evaluate('document.querySelectorAll("#chat-files .file-card").length===2'), 'capture');
  await click('#chat-files button + button');
  await evaluate(`{
    const clipboardData = new DataTransfer();
    clipboardData.items.add(new File(['paste-data'],'sample.png',{type:'image/png'}));
    document.dispatchEvent(new ClipboardEvent('paste',{clipboardData}));
  }`);
  await until(() => evaluate('document.querySelectorAll("#chat-files .file-card").length===2'), 'paste');
  await click('#btn-send-chat');
  await until(() => evaluate('Boolean(window.sentFiles)'), 'send');
  assert.deepEqual(await evaluate('sentFiles[3]'), ['screen1','file1']);
  assert.equal(await evaluate('sentFiles[4] === chatId'), true);
  await evaluate("ws.receive({type:'chat.done',id:sentFiles[0],text:'Ответ'})");
  assert.equal(await evaluate('document.querySelectorAll(".chat-bubble .file-card").length'), 2);
  assert.equal(await evaluate('document.querySelector("#chat-files").hidden'), true);
  await evaluate(`{
    ws.receive({type:'chat.user', id:'voice', text:'Астра, что на экране?'});
    ws.receive({type:'chat.screen', id:'voice', token:'screen2'});
    ws.receive({type:'chat.delta', id:'voice', text:'Private screen text', local_preview:true});
    ws.receive({type:'chat.done', id:'voice', text:'Private screen text'});
  }`);
  await until(() => evaluate('document.querySelectorAll(".chat-bubble .file-card").length===3'), 'voice preview');
  assert.doesNotMatch(await evaluate('localStorage.astra_chat_history_v1'), /screen1|paste-data|unique-text|AAAA|Private screen text/);
});

