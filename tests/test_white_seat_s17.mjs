import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import test from 'node:test';
import { edge, openEdge } from './dashboard_edge.mjs';

test('White · fitted lap, repeated pose changes, head gestures and disposal',
  { skip: !existsSync(edge), timeout: 60000 }, async t => {
  const { navigate, evaluate, setViewport, shot } = await openEdge(t, () => {}, process.env.ASTRA_TEST_SHOTS_DIR);
  await setViewport(650,740);
  await navigate('avatar/avatar.html');
  const inspect = async () => {
    const {loadCharacter} = await import('./character.mjs');
    document.body.replaceChildren();
    document.body.style.setProperty('background','linear-gradient(#91a9d5 467px,white 468px,#30446d 469px)','important');
    const canvas = document.createElement('canvas');
    canvas.style.cssText = 'position:absolute;top:0;left:35px;width:580px;height:730px';
    document.body.append(canvas);
    const v = window.whiteTest = await loadCharacter(canvas, {kind:'3d', model:'white-haired-girl'}, true);
    let skirt;
    v.vrm.scene.traverse(node => {
      if (node.isSkinnedMesh && [node.material].flat().some(m=>m.name.includes('Bottoms_01_CLOTH'))) skirt=node;
    });
    const original = skirt.geometry;
    v.setPose('sitting');
    const fit = skirt.geometry;
    const head = v.vrm.humanoid.getNormalizedBoneNode('head');
    const baseline = head.rotation.toArray();
    v.render(.016);
    const b = v.headBounds;
    const hit = v.hitHead(b.x,b.y) && !v.hitHead(.5,.8) && b.y < .4 && b.y > .05;
    v.poke('pet');
    for (let i=0;i<8;i++) v.render(.1);
    const stable = baseline.every((value,i)=>value===head.rotation.toArray()[i]);
    let restored = true;
    for (let i=0;i<3;i++) {
      v.setPose('walking');
      v.render(.04);
      restored &&= skirt.geometry === original;
      v.setPose('standing');
      restored &&= skirt.geometry === original;
      v.setPose('sitting');
      restored &&= skirt.geometry === fit;
    }
    v.render(.016);
    const gl = v.renderer.getContext();
    const width = gl.drawingBufferWidth, height = gl.drawingBufferHeight;
    const rgba = new Uint8Array(width*height*4);
    gl.readPixels(0,0,width,height,gl.RGBA,gl.UNSIGNED_BYTE,rgba);
    // Both thighs must remain under opaque dark fabric, including the
    // triangle between the wrists and the knees on the old spring mesh.
    let covered = 0, count = 0;
    for (let y=.585;y<.635;y+=.004) for (let x=.46;x<.62;x+=.004) {
      const at = 4*(Math.floor(height*(1-y))*width+Math.floor(x*width));
      if (rgba[at+3]>220 && rgba[at]<100) covered++;
      count++;
    }
    const wrist = side => vrmWrist(side).getWorldPosition(head.position.clone()).project(v.camera).x;
    function vrmWrist(side) { return v.vrm.humanoid.getNormalizedBoneNode(side + 'Hand'); }
    return {hit,stable,restored,changed:fit!==original,coverage:covered/count,
      separation: Math.abs(wrist('left') - wrist('right'))};
  };
  const result = await evaluate('('+inspect.toString()+')()');
  await shot('white-sit');
  assert.equal(result.changed, true);
  assert.ok(result.separation > .22, JSON.stringify(result));
  assert.ok(result.coverage>.97, JSON.stringify(result));
  assert.ok(result.hit && result.stable && result.restored, JSON.stringify(result));
  assert.equal(await evaluate('whiteTest.dispose(); whiteTest.vrm===null && whiteTest.seat===null'), true);
});
