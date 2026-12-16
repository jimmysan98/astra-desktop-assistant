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
  window.change = (id, value) => {
    el(id).value = value;
    el(id).dispatchEvent(new Event('change', { bubbles: true }));
  };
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
  const { click, evaluate: read, setViewport, navigate, events, origin, shot } =
    await openEdge(t, fixture, process.env.ASTRA_TEST_SHOTS_DIR);
  const open = async (suffix = '') => {
    await navigate('dashboard/dashboard.html' + suffix);
    await until(() => read('!!document.querySelector("[data-section=pf-ai]")'), 'AI settings independent of microphone');
    await click('[data-tab=settings]');
    await click('[data-section=pf-ai]');
  };
  await setViewport(1040, 680);
  await open();
  assert.ok(await read(`el('catalog').disabled && el('provider').value === 'none' && el('model').value === ''`));
  assert.equal(await read('qa.catalogs.length'), 0);
  await read("change('provider','gemini');el('model').value='test-manual'");
  await click('#pf-refresh');
  await read("change('provider','deepseek')");
  assert.ok(await read("!el('refresh').disabled && !el('model').value"));
  await click('#pf-refresh');
  await read("qa.gemini({models:['stale']});qa.deepseek({models:['first','chosen','custom/'+'x'.repeat(110)]})");
  assert.ok(await read("!el('catalog').textContent.includes('stale') && !el('model').value"));
  await click('#pf-save');
  assert.equal(await read('qa.saved.length'), 0);
  await read("change('catalog','chosen')");
  assert.equal(await read("el('status').textContent"), '');
  await shot('chat-model-catalog');
  await read("change('provider','gemini')");
  assert.equal(await read("el('model').value"), 'test-manual');
  await click('#pf-refresh');
  await read("qa.gemini({error:'Нет каталога'})");
  assert.ok(await read("el('catalog-note').dataset.error === 'yes' && !el('manual').hidden"));
  await read("change('provider','openai')");
  assert.ok(await read("el('refresh').disabled && el('clear').hidden"));
  await read("el('secret').value='fake-test-only'");
  await click('#pf-add');
  assert.ok(await read("!el('refresh').disabled && !el('secret').value"));
  await read("change('provider','deepseek')");
  assert.equal(await read("el('catalog').value"), 'chosen');
  await click('#pf-save');
  assert.deepEqual(await read('qa.saved.map(row => [row.provider,row.model,row.microphone])'),
    [['deepseek', 'chosen', 'Test mic']]);
  assert.ok(!JSON.stringify(await read('qa.saved')).includes('fake-test-only'));
  await setViewport(820, 530);
  await open('?restored');
  assert.equal(await read("el('catalog').value"), 'chosen');
  assert.deepEqual(await read('qa.catalogs'), []);
  await read("change('catalog','__manual__');el('model').value='manual-v2'");
  await shot('chat-model-manual-narrow');
  assert.ok(await read("el('ai').scrollWidth <= el('ai').clientWidth + 1"));
  assert.ok(await read("el('save').getBoundingClientRect().top >= el('model').getBoundingClientRect().bottom"));
  await click('#pf-save');
  await open('?offline');
  assert.ok(await read("el('provider').disabled && el('catalog').disabled && el('cloud').hidden"));
  await click('#pf-save');
  assert.equal(await read('qa.saved[0].model'), 'manual-v2');
  assert.deepEqual(await read('qa.catalogs'), []);
  assert.deepEqual(events.filter(e => e.method === 'Runtime.exceptionThrown'), []);
  assert.deepEqual(events.filter(e => e.method === 'Network.requestWillBeSent')
    .map(e => e.params.request.url).filter(url => /^https?:/.test(url) && !url.startsWith(origin + '/')), []);
});
