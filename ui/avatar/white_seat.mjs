// Corrective shape for the bundled White_Haired_Girl. Its skirt springs are
// children of the thighs, which fold the hem through the lap at 90 degrees.
// Keep the original mesh for locomotion, and never mutate the source VRM.
import { MathUtils, MeshStandardMaterial, DoubleSide, BufferAttribute } from 'three';

const smooth = MathUtils.smoothstep;
const mix = MathUtils.lerp;

export function whiteSeat(vrm) {
  let skirt;
  vrm.scene.traverse(mesh => {
    if (mesh.isSkinnedMesh && mesh.geometry.attributes.position.count === 723 &&
        [mesh.material].flat().some(m => m.name === 'N00_001_03_Bottoms_01_CLOTH (Instance)')) skirt = mesh;
  });
  if (!skirt) return null;
  const hip = skirt.skeleton.bones.indexOf(vrm.humanoid.getRawBoneNode('hips'));
  if (hip < 0) return null;
  const original = skirt.geometry, seated = original.clone();
  const baseMaterial = skirt.material;
  const cloth = new MeshStandardMaterial({color: 0x222540, side: DoubleSide, vertexColors: true,
    roughness: .97, metalness: 0, toneMapped: false});
  vrm.scene.traverse(mesh => {
    for (const m of [mesh.material].flat()) {
      if (!m || m.isOutline) continue;
      if (m.name.includes('_Tops_01_CLOTH')) {
        m.emissiveMap = null;
        m.emissive?.setHex(0x111428);
      }
    }
  });
  const {position,skinIndex,skinWeight} = seated.attributes;
  const colors = new Float32Array(3*position.count).fill(1);
  for (let i=0; i<position.count; ++i) {
    const x=position.getX(i), y=position.getY(i), z=position.getZ(i);
    if (y >= .486) continue;
    // In bind space the knees point down -Z. Raise the front panel over
    // both thighs, let its edge fall over the knees, and fan the sides out.
    const f = MathUtils.clamp((.474-y)/.164,0,1);
    const front = smooth(-z, -.046, .056);
    const lap = .474 - .026*f - .046*smooth(f,.70,1);
    const drape = mix(Math.max(.369, y), lap, front);
    const weight = smooth(.486-y,0,.035);
    position.setXYZ(i, x*(1+.04*f) - .012*f*front, mix(y,drape,weight),
      z - (.147*f + .016*Math.sin(Math.PI*f))*front*weight);
    const fold = .84 + .28*Math.cos(18*Math.atan2(x,z))*f;
    colors.fill(fold,3*i,3*i+3);
    skinIndex.setXYZW(i, hip,0,0,0);
    skinWeight.setXYZW(i, 1,0,0,0);
  }
  seated.setAttribute('color',new BufferAttribute(colors,3));
  seated.computeVertexNormals();
  seated.computeBoundingSphere();
  return {
    set(sitting) {
      skirt.geometry = sitting ? seated : original;
      skirt.material = sitting ? cloth : baseMaterial;
    },
    dispose() {
      skirt.geometry = original;
      skirt.material = baseMaterial;
      seated.dispose();
      cloth.dispose();
    },
  };
}
