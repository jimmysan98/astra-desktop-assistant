const VISEMES = ['aa', 'ih', 'ou', 'ee', 'oh'];
const CHANNELS = ['rms', ...VISEMES];
const FRAME_SIZE = 32;
const FRAME_TIMEOUT_MS = 200;

const clampWeight = (value) => Math.max(0, Math.min(1, value));

export function decodeVisemeFrame(buffer) {
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength !== FRAME_SIZE) return null;
  const view = new DataView(buffer);
  if (view.getUint8(0) !== 1 || view.getUint8(1) !== 1) return null;

  const frame = {
    speaking: (view.getUint16(2, true) & 1) !== 0,
    seq: view.getUint32(4, true),
  };
  for (const [index, channel] of CHANNELS.entries()) {
    const value = view.getFloat32(8 + index * 4, true);
    if (!Number.isFinite(value)) return null;
    frame[channel] = clampWeight(value);
  }
  return frame;
}

export class LipsyncController {
  constructor() {
    this.weights = { aa: 0, ih: 0, ou: 0, ee: 0, oh: 0 };
    this.currentRMS = 0;
    this.resetStream();
  }

  receive(buffer, now = performance.now()) {
    const frame = decodeVisemeFrame(buffer);
    if (!frame) return;

    // Compare the unsigned sequence numbers across u32 wraparound.
    const distance = (frame.seq - this.lastSeq) >>> 0;
    if (this.lastSeq !== null && (distance === 0 || distance >= 0x80000000)) return;
    this.lastSeq = frame.seq;
    this.frame = frame;
    this.lastFrameAt = now;
    return frame;
  }

  resetStream() {
    this.lastSeq = null;
    this.silence();
  }

  silence() {
    this.frame = null;
    this.lastFrameAt = -Infinity;
  }

  update(deltaTime, now = performance.now()) {
    const active = this.frame?.speaking && now - this.lastFrameAt <= FRAME_TIMEOUT_MS;
    const attack = 1 - Math.exp(-28 * deltaTime);
    const release = 1 - Math.exp(-16 * deltaTime);
    const follow = (current, target) => current + (target - current) * (target > current ? attack : release);

    for (const name of VISEMES) {
      this.weights[name] = follow(this.weights[name], active ? this.frame[name] : 0);
    }
    this.currentRMS = follow(this.currentRMS, active ? this.frame.rms : 0);
  }

  applyToVRM(vrm, surpriseMouth = 0) {
    const expressions = vrm?.expressionManager;
    if (!expressions) return;

    for (const name of VISEMES) {
      const weight = name === 'aa' ? Math.max(this.weights.aa, surpriseMouth) : this.weights[name];
      expressions.setValue(name, weight);
    }
  }

  getWeights() {
    return { ...this.weights };
  }
}
