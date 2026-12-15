// A fixed allowlist keeps untrusted URLs and remote resources out of avatar messages.
// Custom local files are accepted strictly as validated binary buffers/Blobs (zero network fetches).
export { validateImageBuffer, validateVrmBuffer } from './avatar_validator.mjs';
import { poseForModel, validPose } from './locomotion.mjs';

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
  const kind = state.kind === '2d' ? '2d' : state.kind === '2.5d' ? '2.5d' : '3d';
  const customFile = await localAsset(state);
  let viewer;
  if (kind === '2d') {
    const { VectorViewer } = await import('./vector_viewer.mjs');
    viewer = new VectorViewer(canvas);
  } else if (kind === '2.5d' && state.model === 'kujira' && !customFile) {
    const { LivLivViewer } = await import('./livliv_viewer.mjs');
    viewer = new LivLivViewer(canvas);
  } else if (kind === '2.5d') {
    const { Portrait25DViewer } = await import('./portrait25d_viewer.mjs');
    viewer = new Portrait25DViewer(canvas);
  } else {
    const { VRMViewer } = await import('./vrm_viewer.js');
    viewer = new VRMViewer(canvas, preview ? { cameraPos: { x: 0, y: 1.36, z: 2.05 } } : {});
  }

  try {
    let vrm;
    if (kind === '2d') {
      vrm = await viewer.loadModel();
    } else if (kind === '2.5d') {
      vrm = await viewer.loadModel(customFile);
    } else if (customFile) {
      vrm = await viewer.loadModel(customFile);
    } else {
      const white = state.model === 'white-haired-girl' || (!state.model && state.custom === true);
      const name = white ? 'White_Haired_Girl.vrm' : 'astra_avatar.vrm';
      const url = new URL('./assets/models/' + name, import.meta.url);
      vrm = await viewer.loadModel(url.href);
    }
    if (kind === '3d' && !vrm?.humanoid) throw new Error('VRM skeleton unavailable');
    viewer.kind = kind;
    viewer.model = state.model || null;
    viewer.direction = state.direction === -1 ? -1 : 1;
    if (kind !== '3d' && !customFile && state.model !== 'kujira') {
      const { dressPortrait } = await import('./illustrated_body.mjs');
      dressPortrait(viewer);
    }
    if (validPose(state.pose)) viewer.setPose?.(poseForModel(state.pose, customFile ? null : viewer.model));
    return viewer;
  } catch (error) {
    viewer.dispose();
    throw error;
  }
}
