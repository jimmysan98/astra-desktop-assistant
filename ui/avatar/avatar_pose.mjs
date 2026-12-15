import * as THREE from 'three';
import { captureArmRest, SEAT_RATIO } from './avatar_motion.mjs';

const node = (vrm, name) => vrm.humanoid?.getNormalizedBoneNode(name);
const world = (vrm, name) => node(vrm, name)?.getWorldPosition(new THREE.Vector3());

// A normalized VRM 0 faces local -Z, VRM 1 faces +Z. Read the normalized
// skeleton axis before applying the scene's VRM 0 half-turn to the camera fit.
export function applyPose(vrm, sitting) {
  const right = Math.sign(node(vrm, 'rightLowerArm')?.position.x || (vrm.meta.metaVersion === '0' ? 1 : -1));
  for (const side of ['left', 'right']) {
    const direction = side === 'right' ? 1 : -1;
    const sideAxis = direction * right;
    const rotate = (joint, x, y, z) => node(vrm, side + joint)?.rotation.set(x, y, z);
    if (sitting) {
      // Thighs extend forward, shins hang almost vertically with the heels
      // tucked slightly under the knees. Keep hands in front of the torso.
      rotate('UpperLeg', 1.51 * right, direction * 0.035, 0);
      rotate('LowerLeg', -1.62 * right, 0, 0);
      rotate('Foot', 0.015 * right, -direction * 0.07, 0);
      rotate('UpperArm', 0.23 * right, 0, -sideAxis * 1.33);
      rotate('LowerArm', 0, direction * 0.94, -sideAxis * 0.41);
      rotate('Hand', -right * 1.45, direction * 0.34, 0);
    } else {
      rotate('UpperLeg', 0, 0, 0);
      rotate('LowerLeg', 0, 0, 0);
      rotate('Foot', 0, 0, 0);
      rotate('UpperArm', 0, 0, -sideAxis * 1.31);
      rotate('LowerArm', 0, direction * 0.19, -sideAxis * 0.09);
      rotate('Hand', 0.33 * right, 0, 0);
    }
  }
  captureArmRest(vrm);
  vrm.humanoid.update();
  vrm.scene.updateMatrixWorld(true);
  // Reset inertia after rotateVRM0 and after snapping to a different pose.
  vrm.springBoneManager?.reset();
  vrm.scene.updateMatrixWorld(true);
}

// A bind-pose box is too wide (T-pose) and ignores skinned knees, shoes and
// head accessories. Project deformed vertices onto camera axes once per pose.
function projectedBounds(scene, view) {
  const box = new THREE.Box3();
  const point = new THREE.Vector3();
  const localToView = new THREE.Matrix4();
  scene.traverseVisible(mesh => {
    if (!mesh.isMesh || !mesh.geometry.attributes.position) return;
    localToView.multiplyMatrices(view, mesh.matrixWorld);
    const count = mesh.geometry.attributes.position.count;
    for (let i = 0; i < count; i++) {
      mesh.getVertexPosition(i, point);
      box.expandByPoint(point.applyMatrix4(localToView));
    }
  });
  if (box.isEmpty() || !Number.isFinite(box.max.y - box.min.y) || box.max.y <= box.min.y) {
    throw new Error('VRM has no visible geometry.');
  }
  return box;
}

export function measurePose(vrm, sitting) {
  const thigh = world(vrm, 'rightUpperLeg'), kneePoint = world(vrm, 'rightLowerLeg');
  const head = world(vrm, 'head');
  const lift = head && thigh && kneePoint
    ? THREE.MathUtils.clamp(((head.y - thigh.y) / thigh.distanceTo(kneePoint) - 1.12) * 0.41, 0.09, 0.21)
    : 0.1;
  const orientation = new THREE.Quaternion().setFromEuler(
    new THREE.Euler(sitting ? -lift : 0, sitting ? -0.28 : 0, 0, 'YXZ')
  );
  const view = new THREE.Matrix4().makeRotationFromQuaternion(orientation).invert();
  const bounds = projectedBounds(vrm.scene, view);
  const project = name => world(vrm, name)?.applyMatrix4(view);
  const hips = project('hips') ?? bounds.getCenter(new THREE.Vector3());
  const hipJoint = project('rightUpperLeg') ?? hips;
  const knee = project('rightLowerLeg');
  const thighLength = knee ? knee.distanceTo(hipJoint) : (bounds.max.y - bounds.min.y) * 0.23;
  // Hip joints are above the underside of the thigh resting on the edge.
  const seat = hipJoint.y - thighLength * 0.19;
  const shoulder = project('rightUpperArm'), elbow = project('rightLowerArm'), wrist = project('rightHand');
  let waveLeft = bounds.min.x;
  if (shoulder && elbow && wrist) {
    const upper = shoulder.distanceTo(elbow), lower = elbow.distanceTo(wrist);
    waveLeft = Math.min(waveLeft, shoulder.x - upper * 0.95 - lower * 0.75);
  }
  const eye = world(vrm, 'leftEye') ?? world(vrm, 'head') ?? world(vrm, 'hips');
  const secondEye = world(vrm, 'rightEye');
  if (eye && secondEye) eye.lerp(secondEye, 0.5);
  return { orientation, bounds, sitting, hips, seat, waveLeft, eye };
}

// Resize only changes the projection, never the skeleton or cached bounds.
export function framePose(camera, aspect, frame) {
  const { orientation, bounds, sitting, hips, seat, waveLeft } = frame;
  const { min, max } = bounds;
  const anchor = sitting ? seat : min.y;
  const ratio = sitting ? SEAT_RATIO : 0.97;
  const height = Math.max(
    (max.y - anchor) / (ratio - 0.045),
    sitting ? (anchor - min.y) / (0.97 - ratio) : 0,
    (max.x - waveLeft) / (0.9 * aspect)
  );
  const width = height * aspect;
  const x = THREE.MathUtils.clamp(hips.x, max.x - width * 0.45, waveLeft + width * 0.45);
  camera.left = -width / 2;
  camera.right = width / 2;
  camera.top = height * ratio;
  camera.bottom = camera.top - height;
  camera.near = height * 0.01;
  camera.far = height * 4 + max.z - min.z;
  camera.quaternion.copy(orientation);
  camera.position.set(x, anchor, max.z + 2 * height).applyQuaternion(orientation);
  camera.updateProjectionMatrix();
  camera.updateMatrixWorld(true);
  return ratio + (anchor - min.y) / height;
}
