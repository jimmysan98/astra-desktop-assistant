import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import test from 'node:test';
import { edge, openEdge, until } from './dashboard_edge.mjs';

function fixture() {
  const offline = location.search.includes('offline');
  const profile = JSON.parse(localStorage.getItem('test-profile') || 'null') || {
    provider: 'none', model: '', name: '', volume: 80, microphone: 'Test mic', wake_name: 'Астра',
    wake_only: true, city: '', persona: '', memory: true, web: false, auto_city: false,
    mcp_url: '', mcp_tools: '', folder: '',
  };
  const keys = { gemini: true, deepseek: true };
  window.qa = { catalogs: [], saved: [], keys };
  window.el = id => document.getElementById('pf-' + id);
  window.pywebview = { api: {
    get_profile: async () => ({ ...profile, offline, native: false, keys }),
    get_settings: async () => ({ theme: 'obsidian', voice: 'xenia', mode: 'chat' }),
    get_click_through: async () => false,
    get_offline_stt_state: async () => ({ running: false }),
    get_audio_input_state: () => new Promise(resolve => { qa.devices = resolve; }),
    save_profile: async next => {
      qa.saved.push(next);
      localStorage.setItem('test-profile', JSON.stringify(next));
      return { ok: true };
    },
    set_ai_key: async (provider, _, remove) => {
      keys[provider] = !remove;
      return { keys, reset: remove && provider === profile.provider };
    },
    list_models: provider => {
      qa.catalogs.push(provider);
      return new Promise(resolve => { qa[provider] = resolve; });
    },
  } };
}

test('Chat models · independent drafts, catalog race, explicit choice, save and offline restore',
    { skip: !existsSync(edge), timeout: 45000 }, async t => {
  const { click, command, evaluate: read, setViewport, navigate, events, origin, shot } =
    await openEdge(t, fixture, process.env.ASTRA_TEST_SHOTS_DIR);
  const press = async selector => {
    const {x, y} = await read(`(() => {
      const button = document.querySelector(${JSON.stringify(selector)});
      button.scrollIntoView({block:'nearest',behavior:'instant'});
      const r = button.getBoundingClientRect();
      const x = r.x + r.width/2, y = r.y + r.height/2;
      if (!button.contains(document.elementFromPoint(x,y))) throw new Error('Covered: ' + button.textContent);
      return {x,y};
    })()`);
    for (const type of ['mousePressed','mouseReleased']) {
      await command('Input.dispatchMouseEvent',{type,x,y,button:'left',clickCount:1});
    }
  };
  const choose = async id => {
    await press('[data-provider=' + id + ']');
    assert.equal(await read("el('providers').querySelector('[aria-current=true]').dataset.provider"),id);
    assert.equal(await read("el('provider').value"),id);
  };
  const open = async (suffix = '') => {
    await navigate('dashboard/dashboard.html' + suffix);
    await until(() => read('!!document.querySelector("[data-section=pf-ai]")'), 'AI settings independent of microphone');
    await click('[data-tab=settings]');
    await click('[data-section=pf-ai]');
  };
  await setViewport(1040, 680);
  await open();
  assert.ok(await read(`el('cloud').hidden && el('provider').value === 'none' && el('model').value === ''`));
  assert.equal(await read('qa.catalogs.length'), 0);
  await shot('chat-provider-buttons');
  for (const id of ['anthropic','openrouter','xai','qwen','none','gemini']) await choose(id);
  await read("el('model').value='test-manual'");
  await press('#pf-refresh');
  await choose('deepseek');
  assert.ok(await read("!el('refresh').disabled && !el('model').value"));
  await press('#pf-refresh');
  await read("qa.gemini({models:['stale']});qa.deepseek({models:['first','chosen','custom/'+'x'.repeat(110)]})");
  assert.ok(await read("!el('catalog').textContent.includes('stale') && !el('model').value"));
  await click('#pf-save');
  assert.equal(await read('qa.saved.length'), 0);
  await press('#pf-catalog button:nth-child(2)');
  assert.ok(await read("el('model').value === 'chosen' && el('status').dataset.error === 'no'"));
  await shot('chat-model-catalog');
  await choose('gemini');
  assert.equal(await read("el('model').value"), 'test-manual');
  await click('#pf-refresh');
  await read("qa.gemini({error:'Нет каталога'})");
  assert.ok(await read("el('catalog-note').dataset.error === 'yes' && !el('manual').hidden"));
  await choose('openai');
  assert.ok(await read("el('refresh').disabled && el('clear').hidden"));
  await read("el('secret').value='fake-test-only'");
  await click('#pf-add');
  assert.ok(await read("!el('refresh').disabled && !el('secret').value"));
  await press('#pf-refresh');
  await read("qa.openai({models:Array.from({length:100},(_,i)=>'model-'+i)})");
  assert.equal(await read("el('catalog').childElementCount"), 60);
  await press('#pf-filter');
  await command('Input.insertText', {text:'MODEL-91'});
  assert.equal(await read("el('catalog').childElementCount"), 1);
  await press('#pf-catalog button');
  assert.equal(await read("el('model').value"),'model-91');
  await choose('deepseek');
  assert.equal(await read("el('model').value"), 'chosen');
  await press('#pf-save');
  assert.deepEqual(await read('qa.saved.map(row => [row.provider,row.model,row.microphone])'),
    [['deepseek', 'chosen', 'Test mic']]);
  assert.ok(!JSON.stringify(await read('qa.saved')).includes('fake-test-only'));
  await setViewport(820, 530);
  await open('?restored');
  assert.equal(await read("el('model').value"), 'chosen');
  assert.deepEqual(await read('qa.catalogs'), []);
  await read("el('model').value='manual-v2'");
  await shot('chat-model-manual-narrow');
  assert.ok(await read("el('ai').scrollWidth <= el('ai').clientWidth + 1"));
  assert.ok(await read("el('save').getBoundingClientRect().top >= el('model').getBoundingClientRect().bottom"));
  await press('#pf-save');
  await open('?offline');
  assert.ok(await read("el('provider').disabled && el('providers').querySelectorAll(':disabled').length === 8 && el('cloud').hidden"));
  await click('#pf-save');
  assert.equal(await read('qa.saved[0].model'), 'manual-v2');
  assert.deepEqual(await read('qa.catalogs'), []);
  assert.deepEqual(events.filter(e => e.method === 'Runtime.exceptionThrown'), []);
  assert.deepEqual(events.filter(e => e.method === 'Network.requestWillBeSent')
    .map(e => e.params.request.url).filter(url => /^https?:/.test(url) && !url.startsWith(origin + '/')), []);
});
