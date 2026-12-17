// A fixed allowlist keeps untrusted URLs and remote resources out of avatar messages.
// Custom local files are accepted strictly as validated binary buffers/Blobs (zero network fetches).
export { validateImageBuffer, validateVrmBuffer } from './avatar_validator.mjs';
import { poseForModel, validPose } from './locomotion.mjs';

export const KUJIRA = Object.freeze({ kind:'2.5d', model:'kujira', label:'Kujira', custom:false });
export const KUJIRA_MINI = Object.freeze({ ...KUJIRA, kind:'2d' });
export const WHITE = Object.freeze({ kind:'3d', model:'white-haired-girl', label:'White_Haired_Girl', custom:true });

export function characterState(state) {
  if (state?.customFile || /^local-[a-f0-9]{64}$/.test(state?.model)) return state;
  let entry = KUJIRA;
  if (state?.kind === '3d' && (state?.model === WHITE.model || state?.custom === true)) entry = WHITE;
  if (state?.kind === '2d' && state?.model === KUJIRA.model) entry = KUJIRA_MINI;
  return { ...state, ...entry };
}

async function localAsset(state) {
  if (state.customFile) return state.customFile;
  if (!/^local-[a-f0-9]{64}$/.test(state.model)) return null;
  const { size, kind, label, model } = state;
  const api = window.pywebview?.api;
  const limit = (kind === '3d' ? 128 : 20) * 1024 * 1024;
  if (!api?.get_avatar_chunk || !Number.isSafeInteger(size) || size < 12 || size > limit) {
    throw new Error('Файл аватара недоступен.');
  }
  const bytes = new Uint8Array(size);
  const step = 768 * 1024;
  for (let offset = 0; offset < size; offset += step) {
    const data = atob(await api.get_avatar_chunk(model, offset));
    if (data.length !== Math.min(step, size - offset)) throw new Error('Неполный файл аватара.');
    for (let i = 0; i < data.length; i++) bytes[offset + i] = data.charCodeAt(i);
  }
  return new File([bytes], label || 'Персонаж');
}

export async function loadCharacter(canvas, state = {}, preview = false) {
  state = characterState(state);
  const kind = state.kind === '2d' && state.model === KUJIRA.model ? '2d' :
    state.kind === '2.5d' ? '2.5d' : '3d';
  const customFile = await localAsset(state);
  let viewer;
  if (kind !== '3d' && state.model === 'kujira' && !customFile) {
    const { LivLivViewer } = await import('./livliv_viewer.mjs');
    viewer = new LivLivViewer(canvas, { mini: kind === '2d' });
  } else if (kind === '2.5d') {
    const { Portrait25DViewer } = await import('./portrait25d_viewer.mjs');
    viewer = new Portrait25DViewer(canvas);
  } else {
    const { VRMViewer } = await import('./vrm_viewer.js');
    viewer = new VRMViewer(canvas, { builtInWhite: !customFile && state.model === WHITE.model });
  }

  try {
    let vrm;
    if (kind !== '3d' || customFile) {
      vrm = await viewer.loadModel(customFile);
    } else {
      const url = new URL('./assets/models/White_Haired_Girl.vrm', import.meta.url);
      vrm = await viewer.loadModel(url.href);
    }
    if (kind === '3d' && !vrm?.humanoid) throw new Error('VRM skeleton unavailable');
    viewer.kind = kind;
    viewer.model = state.model || null;
    viewer.direction = state.direction === -1 ? -1 : 1;
    if (validPose(state.pose)) viewer.setPose?.(poseForModel(state.pose, customFile ? null : viewer.model));
    return viewer;
  } catch (error) {
    viewer.dispose();
    throw error;
  }
}
