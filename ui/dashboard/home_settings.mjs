import { icon } from './home_ui.mjs';

const get = id => document.getElementById(id);

export function initSettingsPages() {
  const sidebar = get('settings-pages');
  const form = get('settings-form');
  const preferences = get('preferences');
  const theme = get('theme-select');
  const palettes = get('theme-choices');
  const sections = new Map([[form.id, form]]);
  const menuButtons = new Map([[form.id, sidebar.querySelector('button')]]);
  let active = form.id;

  function show(id) {
    if (!sections.has(id)) return;
    active = id;
    for (const [key, element] of sections) {
      element.hidden = key !== active;
      const button = menuButtons.get(key);
      if (key === active) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    }
    // If the bridge failed to load, leave its error message next to the appearance settings.
    preferences.hidden = active === form.id && sections.size > 1;
  }

  sidebar.addEventListener('click', event => {
    const button = event.target.closest('button[data-section]');
    if (!button) return;
    show(button.dataset.section);
    document.querySelector('.main-viewport').scrollTop = 0;
  });

  function populate() {
    for (const section of preferences.querySelectorAll('.pref-grid > section')) {
      const title = section.querySelector('h2')?.textContent;
      if (!title) continue;
      section.id ||= 'settings-section-' + sections.size;
      if (sections.has(section.id)) continue;
      const symbol = section.querySelector('#pf-microphone') ? 'mic'
        : section.querySelector('#pf-provider') ? 'spark'
        : section.querySelector('#pf-web') ? 'globe'
        : section.querySelector('#pf-mcp_url') ? 'link' : 'profile';
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.section = section.id;
      button.setAttribute('aria-controls', section.id);
      button.append(icon(symbol), title);
      sidebar.append(button);
      sections.set(section.id, section);
      menuButtons.set(section.id, button);
    }
    show(active);
  }

  for (const option of theme.options) {
    const button = document.createElement('button');
    button.type = 'button';
    button.disabled = theme.disabled;
    button.dataset.palette = option.value;
    const preview = document.createElement('span');
    preview.className = 'theme-preview';
    preview.setAttribute('aria-hidden', 'true');
    const label = document.createElement('span');
    label.append(option.label, icon('check'));
    button.append(preview, label);
    button.addEventListener('click', () => {
      if (theme.disabled || theme.value === option.value) return;
      theme.value = option.value;
      theme.dispatchEvent(new Event('change'));
    });
    palettes.append(button);
  }
  theme.hidden = true;

  function render() {
    for (const button of palettes.children) {
      button.disabled = theme.disabled;
      button.setAttribute('aria-pressed', String(button.dataset.palette === theme.value));
    }
  }
  render();

  return {
    populate,
    render,
    reveal(target) {
      const section = target.closest('#preferences section, #settings-form');
      if (section) show(section.id);
    },
  };
}

export function renderProfile(profile) {
  const wakeName = profile.wake_name?.trim() || 'Астра';
  const identity = get('home-identity');
  identity.textContent = wakeName === 'Астра' ? 'твоя Астра' : wakeName;
  identity.dataset.long = String(identity.textContent.length > 15);
  const preview = get('tts-test-input');
  if (preview.value === preview.defaultValue) {
    preview.value = preview.defaultValue = 'Привет, я ' + wakeName + '.';
  }
  const device = get('voice-mic-device');
  device.textContent = profile.microphone?.trim() || 'Устройство по умолчанию';
  device.title = device.textContent;
  get('chat-mic-readout').title = device.textContent;
  for (const id of ['voice-wake-hint', 'chat-wake-hint']) {
    const hint = get(id);
    hint.hidden = !profile.wake_only;
    hint.textContent = 'Начните с «' + wakeName + '»';
  }
  const offline = get('pf-offline')?.hidden === false;
  const active = profile.provider && profile.provider !== 'none' && !offline;
  const provider = Array.from(get('pf-providers')?.children || []).find(o => o.dataset.provider === profile.provider);
  const label = active ? provider?.textContent || profile.provider : 'Только команды';
  get('agent-provider').textContent = label;
  get('ai-provider-name').textContent = label;
  get('ai-provider-hint').textContent = active ? profile.model || 'Модель по умолчанию'
    : offline ? 'Автономный запуск. Для чата с облачной моделью откройте run.bat.'
    : 'Подключите облачную модель, чтобы общаться с ассистентом.';
}
