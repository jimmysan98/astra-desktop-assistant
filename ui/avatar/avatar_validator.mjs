/**
 * Pure binary validators for local 3D (.vrm / glTF 2.0 GLB) and 2.5D portrait image assets.
 * Safe to import in both browser modules and Node.js unit tests (zero DOM/WebGL dependencies).
 */

const GLB_MAGIC = 0x46546c67; // 'glTF' little-endian
const GLB_VERSION_2 = 2;
const CHUNK_JSON = 0x4e4f534a; // 'JSON' little-endian
const DEFAULT_MAX_VRM_BYTES = 128 * 1024 * 1024;
const DEFAULT_MAX_IMAGE_BYTES = 20 * 1024 * 1024;
const SAFE_DATA_IMAGE_URI = /^data:image\/(?:png|jpeg|webp|ktx2);base64,[A-Za-z0-9+/=\s]+$/i;
const SAFE_DATA_BIN_URI = /^data:application\/(?:octet-stream|gltf-buffer);base64,[A-Za-z0-9+/=\s]+$/i;

function toUint8View(input) {
  if (input instanceof ArrayBuffer) return new Uint8Array(input);
  if (ArrayBuffer.isView(input)) return new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
  throw new Error('Ожидается бинарный буфер файла.');
}

function assertNoExternalUris(json) {
  if (Array.isArray(json.buffers)) {
    for (const buf of json.buffers) {
      if (buf && typeof buf.uri === 'string' && buf.uri.length > 0 && !SAFE_DATA_BIN_URI.test(buf.uri)) {
        throw new Error('Внешние ссылки в буферах VRM запрещены.');
      }
    }
  }
  if (Array.isArray(json.images)) {
    for (const img of json.images) {
      if (img && typeof img.uri === 'string' && img.uri.length > 0 && !SAFE_DATA_IMAGE_URI.test(img.uri)) {
        throw new Error('Внешние текстуры и неподдерживаемые URI в VRM запрещены.');
      }
    }
  }
}

export function validateVrmBuffer(input, { maxBytes = DEFAULT_MAX_VRM_BYTES } = {}) {
  const bytes = toUint8View(input);
  if (bytes.byteLength < 20) {
    throw new Error('Файл слишком короткий и не является корректным .vrm.');
  }
  if (bytes.byteLength > maxBytes) {
    throw new Error('Файл .vrm превышает допустимый размер.');
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const magic = view.getUint32(0, true);
  const version = view.getUint32(4, true);
  const totalLength = view.getUint32(8, true);

  if (magic !== GLB_MAGIC) {
    throw new Error('Неверный формат файла: ожидается бинарный контейнер glTF (.vrm).');
  }
  if (version !== GLB_VERSION_2) {
    throw new Error('Поддерживается только glTF 2.0 (VRM 0.0 / 1.0).');
  }
  if (totalLength < 20 || totalLength > bytes.byteLength) {
    throw new Error('Повреждённый VRM-файл: некорректная длина контейнера GLB.');
  }

  const chunkLength = view.getUint32(12, true);
  const chunkType = view.getUint32(16, true);
  if (chunkType !== CHUNK_JSON || chunkLength === 0 || 20 + chunkLength > totalLength) {
    throw new Error('Повреждённый VRM-файл: отсутствует корректный JSON-блок.');
  }

  let json;
  try {
    const jsonBytes = bytes.subarray(20, 20 + chunkLength);
    json = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(jsonBytes));
  } catch {
    throw new Error('Повреждённый VRM-файл: не удалось разобрать JSON-метаданные.');
  }

  if (!json || typeof json !== 'object' || Array.isArray(json)) {
    throw new Error('Некорректная структура JSON в VRM-файле.');
  }

  const extensions = json.extensions && typeof json.extensions === 'object' ? json.extensions : {};
  const vrm1 = extensions.VRMC_vrm;
  const vrm0 = extensions.VRM;
  if (!vrm1 && !vrm0) {
    throw new Error('Файл glTF не содержит VRM-расширение (VRM 0.x или VRMC_vrm 1.0).');
  }

  const humanoid = vrm1?.humanoid?.humanBones || vrm0?.humanoid?.humanBones;
  const hasBones = Array.isArray(humanoid)
    ? humanoid.length > 0
    : Boolean(humanoid && typeof humanoid === 'object' && Object.keys(humanoid).length > 0);
  if (!hasBones) {
    throw new Error('В VRM-файле отсутствует описание скелета (humanoid).');
  }

  assertNoExternalUris(json);

  const meta = vrm1?.meta || vrm0?.meta || {};
  const title = String(meta.name || meta.title || 'Пользовательский VRM').trim().slice(0, 80) || 'Пользовательский VRM';
  const author = Array.isArray(meta.authors)
    ? String(meta.authors[0] || '').trim().slice(0, 80)
    : String(meta.author || '').trim().slice(0, 80);

  return {
    version: vrm1 ? '1.0' : '0.0',
    title,
    author,
    extensions: Object.keys(extensions),
    byteLength: totalLength,
  };
}

export function validateImageBuffer(input, { maxBytes = DEFAULT_MAX_IMAGE_BYTES } = {}) {
  const bytes = toUint8View(input);
  if (bytes.byteLength < 12) {
    throw new Error('Файл изображения повреждён или пуст.');
  }
  if (bytes.byteLength > maxBytes) {
    throw new Error('Изображение превышает допустимый размер (20 МБ).');
  }
  // PNG: 89 50 4E 47 0D 0A 1A 0A
  if (bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47
      && bytes[4] === 0x0d && bytes[5] === 0x0a && bytes[6] === 0x1a && bytes[7] === 0x0a) {
    return { mime: 'image/png', byteLength: bytes.byteLength };
  }
  // JPEG: FF D8 FF
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
    return { mime: 'image/jpeg', byteLength: bytes.byteLength };
  }
  // WebP: RIFF .... WEBP
  if (bytes[0] === 0x52 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x46
      && bytes[8] === 0x57 && bytes[9] === 0x45 && bytes[10] === 0x42 && bytes[11] === 0x50) {
    return { mime: 'image/webp', byteLength: bytes.byteLength };
  }
  throw new Error('Поддерживаются только локальные изображения PNG, JPEG или WebP.');
}
