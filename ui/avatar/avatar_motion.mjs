const EMOTIONS = ['happy', 'sad', 'angry', 'surprised', 'neutral'];
const EMOTION_MS = 2400;
const WAVE_MS = 1600;
const clamp = (value) => Math.max(-1, Math.min(1, value));
const smoothstep = (value) => value * value * (3 - 2 * value);
export const SEAT_RATIO = 0.64;
export const LYING_RATIO = 0.72;

// Share the contact geometry between the native overlay and the model tab.
// Move the pointer surface along with the art. Only transparent space may
// extend below the screen, and uploaded models have unknown bounds.
export function positionTaskbarSeat(container, model, seatLift) {
  const lift = Number.isFinite(seatLift) ? Math.min(1 - SEAT_RATIO, Math.max(0, seatLift)) : 0;
  const margin = model === 'kujira' ? .12 : model === 'white-haired-girl' ? .03 : 0;
  const offset = Math.min(lift, margin);
  container.style.setProperty('--figure-offset', offset * 100 + '%');
  container.style.setProperty('--perch-top', (SEAT_RATIO + offset) * 100 + '%');
  container.style.setProperty('--perch-height', (lift - offset) * 100 + '%');
  container.toggleAttribute('data-perch', lift > offset);
  return SEAT_RATIO + lift;
}

// Supersample small figures where hair, eyelashes and fabric trim would
// otherwise alias. Bound the extra work when the preview is enlarged.
export function renderScale(width, height, cap = 2) {
  const budget = Math.sqrt(760000 / Math.max(1, width * height));
  return Math.min(cap, Math.max(1, budget));
}

// Poses can change while a gesture is active. Keep the current relaxed pose with
// the skeleton so a returning hand always lands on the hip or on the lap.
const arms = new WeakMap();
export function captureArmRest(vrm) {
  const joints = ['rightUpperArm', 'rightLowerArm', 'rightHand'].map(name => {
    const bone = vrm.humanoid?.getNormalizedBoneNode(name);
    return bone && { bone, rest: bone.rotation.clone() };
  });
  if (!joints.some(Boolean)) return;
  const sign = Math.sign(joints[1]?.bone.position?.x || 1);
  arms.set(vrm, { joints, sign });
}

function wave(arm, blend, swing) {
  const { joints, sign } = arm;
  // Fold the elbow before raising the upper arm to avoid a straight-arm sweep.
  const bend = 1 - (1 - blend) ** 3;
  const rotate = (joint, x, y, z, t) => {
    if (!joint) return;
    const { bone, rest } = joint;
    bone.rotation.x = (rest.x || 0) * (1 - t) + x * t;
    bone.rotation.y = (rest.y || 0) * (1 - t) + y * t;
    bone.rotation.z = rest.z * (1 - t) + sign * z * t;
  };
  rotate(joints[0], 0.1 * sign, 0.4, -0.48, blend);
  rotate(joints[1], 0, 0.06, 2.07 + swing * 0.16, bend);
  rotate(joints[2], 1.4 * sign, 0.05, swing * 0.35, blend);
}

export function screenPointToGaze(point, viewport, rect, pixelRatio) {
  const localX = point.x / pixelRatio - viewport.screenX - rect.left;
  const localY = point.y / pixelRatio - viewport.screenY - rect.top;
  return { x: clamp(localX / rect.width * 2 - 1), y: clamp(1 - localY / rect.height * 2) };
}

export class AvatarCues {
  constructor(vrm) {
    this.vrm = vrm;
    this.expressions = vrm.expressionManager;
    this.emotion = 'neutral';
    this.emotionUntil = -Infinity;
    this.waveStartedAt = -Infinity;
    this.weights = Object.fromEntries(EMOTIONS.map((name) => [name, 0]));
    // VRM 0 exporters often store Surprised as a case-sensitive custom blend shape.
    this.surpriseName = ['surprised', 'Surprised'].find(name => this.expressions?.getExpression(name));
    this.hasSurpriseExpression = Boolean(this.surpriseName);
    this.surpriseMouth = 0;
    if (!arms.has(vrm)) captureArmRest(vrm);
  }

  receive({ emotion, gesture }, now = performance.now()) {
    if (EMOTIONS.includes(emotion)) {
      this.emotion = emotion;
      this.emotionUntil = now + EMOTION_MS;
    }
    if (gesture === 'wave') this.waveStartedAt = now;
  }

  update(deltaTime, now) {
    const emotion = now < this.emotionUntil ? this.emotion : 'neutral';
    const easing = 1 - Math.exp(-13 * deltaTime);
    for (const name of EMOTIONS) {
      const target = name === emotion ? 1 : 0;
      const weight = this.weights[name] + (target - this.weights[name]) * easing;
      this.weights[name] = weight;
      this.expressions?.setValue(name === 'surprised' ? this.surpriseName || name : name, weight);
    }
    // The bundled VRM 0.0 model has no surprise preset. Its open-mouth morph provides that cue.
    this.surpriseMouth = this.hasSurpriseExpression ? 0 : this.weights.surprised * 0.45;

    if (!Number.isFinite(this.waveStartedAt)) return;
    const t = Math.max(0, Math.min(1, (now - this.waveStartedAt) / WAVE_MS));
    const blend = smoothstep(Math.min(t * 5, (1 - t) * 5, 1));
    const swing = Math.sin(t * Math.PI * 8) * blend;
    const arm = arms.get(this.vrm);
    if (arm) wave(arm, blend, swing);
    if (t === 1) this.waveStartedAt = -Infinity;
  }
}
