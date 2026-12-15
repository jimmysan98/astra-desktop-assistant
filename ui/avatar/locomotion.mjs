// Cycle length matches DesktopMotion's 0.38 viewport heights per second.
export const WALK_HZ = 1.08;
export const TAU = 2 * Math.PI;
export const validPose = pose => ['standing', 'walking', 'sitting', 'lying'].includes(pose);
export const lyingAnchor = anchor => anchor === 'window_lie' || anchor === 'taskbar_lie';
export const validAnchor = anchor => lyingAnchor(anchor) ||
  ['free', 'taskbar', 'window', 'walk', 'taskbar_sit', 'auto'].includes(anchor);
export function poseForModel(pose, model) {
  if (pose === 'lying' && model !== 'kujira') return 'sitting';
  return validPose(pose) ? pose : 'standing';
}
export const isResting = pose => pose === 'sitting' || pose === 'lying';
export const seatInstead = anchor => anchor === 'window_lie' ? 'window' : anchor === 'taskbar_lie' ? 'taskbar_sit' : anchor;
export const anchorPose = anchor => (['walk', 'auto'].includes(anchor) ? 'walking'
  : lyingAnchor(anchor) ? 'lying' : ['window', 'taskbar_sit'].includes(anchor) ? 'sitting' : 'standing');
const limit = x => Math.max(-1, Math.min(1, x));

export function footPath(phase) {
  // During stance the foot travels back at a constant speed. The toe then
  // clears the floor and the foot swings forward before the next heel strike.
  const t = phase - Math.floor(phase);
  const stance = 0.56;
  if (t < stance) return { reach: 1 - 2 * t / stance, lift: 0, toe: 0 };
  const u = (t - stance) / (1 - stance);
  const lift = Math.sin(Math.PI * u);
  return { reach: 2 * u * u * (3 - 2 * u) - 1, lift: lift * lift, toe: lift * Math.sin(TAU * u) };
}

// Two-link inverse kinematics for a leg in its sagittal plane.
export function solveLeg(upper, lower, forward, down) {
  const bend = Math.acos(limit((forward ** 2 + down ** 2 - upper ** 2 - lower ** 2) / (2 * upper * lower)));
  const thigh = Math.atan2(forward, down) + Math.atan2(lower * Math.sin(bend), upper + lower * Math.cos(bend));
  return { thigh, bend, ankle: bend - thigh };
}

export class WalkRig {
  constructor(vrm) {
    const node = name => vrm.humanoid.getNormalizedBoneNode(name);
    this.hips = node('hips');
    this.rest = this.hips?.position.clone();
    this.rotation = this.hips?.rotation.clone();
    this.sign = Math.sign(node('rightLowerArm')?.position.x || (vrm.meta.metaVersion === '0' ? 1 : -1));
    this.sides = ['left', 'right'].map(side => {
      const leg = node(side + 'UpperLeg'), knee = node(side + 'LowerLeg'), foot = node(side + 'Foot');
      return { leg, knee, foot, arm: node(side + 'UpperArm'), elbow: node(side + 'LowerArm'),
        upper: knee?.position.length() || 0, lower: foot?.position.length() || 0 };
    });
    this.reset();
  }

  reset() {
    this.time = 0;
    this.yaw = 0;
    if (this.hips) {
      this.hips.rotation.copy(this.rotation);
      this.hips.position.copy(this.rest);
    }
  }

  update(dt, pose, direction, waving) {
    if (!this.hips || pose === 'standing') return;
    this.time += Math.min(dt, 0.1);
    const { hips, sign } = this;
    const phase = this.time * WALK_HZ;
    const beat = phase * TAU;
    const seated = pose === 'sitting';
    const turn = direction === -1 ? -1 : 1;
    this.yaw += (turn * 1.06 - this.yaw) * (1 - Math.exp(-11 * dt));
    const bounce = 0.031 + 0.021 * Math.cos(2 * beat - 0.38);
    for (let i = 0; i < 2; i++) {
      const { leg, knee, foot, arm, elbow, upper, lower } = this.sides[i];
      if (!leg || !knee || !foot || !upper || !lower) continue;
      if (seated) {
        const swing = (.095 + .035 * Math.sin(this.time * .72)) * Math.sin(this.time * 2.35 + i * 2.6);
        knee.rotation.x = sign * (-1.63 + (i ? .065 : -.065) + swing);
        foot.rotation.x = sign * (.07 - swing * .6);
        continue;
      }
      const length = upper + lower;
      const { reach, lift, toe } = footPath(phase + 0.5 * i);
      const { thigh, bend, ankle } = solveLeg(upper, lower,
        length * 0.24 * reach, length * (1 - bounce - lift * 0.145));
      leg.rotation.x = sign * thigh;
      knee.rotation.x = -sign * bend;
      foot.rotation.x = sign * (ankle - toe * 0.31);
      // Torso weight shifts over the supporting leg. Opposite arm advances.
      const side = i ? 1 : -1;
      if (arm && !(i && waving)) {
        arm.rotation.x = -sign * reach * 0.35;
        arm.rotation.z = -side * sign * (1.38 - Math.abs(reach) * 0.04);
        if (elbow) elbow.rotation.y = side * (0.31 - reach * 0.11);
      }
      hips.position.y = this.rest.y - length * bounce;
      hips.position.x = this.rest.x - sign * length * 0.028 * Math.sin(beat);
      hips.rotation.y = this.rotation.y + this.yaw + Math.cos(beat) * 0.075;
      hips.rotation.z = this.rotation.z + sign * Math.sin(beat) * 0.026;
    }
  }
}
