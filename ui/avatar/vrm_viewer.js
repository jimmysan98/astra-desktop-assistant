/**
 * Astra Desktop Assistant - 3D VRM Viewer Module
 * Handles Three.js Scene, Camera, Lighting, WebGLRenderer, GLTFLoader, VRMLoaderPlugin,
 * binary GLB v2 + VRM validation, local ArrayBuffer/File loading, and clean disposal.
 */

import * as THREE from 'three';
import { applyPose, framePose, measurePose } from './avatar_pose.mjs';
import { whiteSeat } from './white_seat.mjs';
import { renderScale } from './avatar_motion.mjs';
import { poseForModel, WalkRig } from './locomotion.mjs';
import { validateVrmBuffer } from './avatar_validator.mjs';
import { GLTFLoader } from '../vendor/GLTFLoader.js';
import { VRMLoaderPlugin, VRMUtils } from '@pixiv/three-vrm';

const SAFE_LOADER_URI = /^(?:blob:|data:image\/(?:png|jpeg|webp|ktx2);|data:application\/(?:octet-stream|gltf-buffer);)/i;

export class VRMViewer {
  constructor(canvasElement, options = {}) {
    this.canvas = canvasElement;
    this.options = Object.assign({
      maxPixelRatio: 2,
      modelUrl: './assets/models/White_Haired_Girl.vrm',
    }, options);

    this.scene = null;
    this.camera = null;
    this.renderer = null;
    this.vrm = null;
    this.lookAtTarget = null;
    this.pose = 'standing';
    this.direction = 1;
    this.feetRatio = 0.97;
    this.frames = new Map();
    this.outlines = new Set();
    this.isLoaded = false;
    this.listeners = new Map();
    this.headPoint = new THREE.Vector3();
    this.nod = 0;

    this._initScene();
    this._initRenderer();
    this._initCamera();
    this._initLights();
    this._initLookAtTarget();

    this.onResize = () => this.resize();
    window.addEventListener('resize', this.onResize);
    this.resize();
  }

  dispose() {
    this.seat?.dispose();
    this.seat = null;
    window.removeEventListener('resize', this.onResize);
    this.listeners.clear();
    if (this.vrm?.scene) {
      this.scene?.remove(this.vrm.scene);
      VRMUtils.deepDispose?.(this.vrm.scene);
    }
    this.frames.clear();
    this.outlines.clear();
    this.scene?.clear();
    // This canvas is reused after 2D/2.5D and on failed imports. Clear the
    // default framebuffer explicitly before handing it back to the overlay.
    this.renderer?.setRenderTarget(null);
    this.renderer?.setClearColor(0x000000, 0);
    this.renderer?.clear(true, true, true);
    this.renderer?.renderLists?.dispose?.();
    this.renderer?.dispose();
    this.walkRig = null;
    this.vrm = null;
    this.renderer = null;
    this.scene = null;
    this.camera = null;
    this.isLoaded = false;
  }

  _initScene() {
    this.scene = new THREE.Scene();
  }

  _initRenderer() {
    this.renderer = new THREE.WebGLRenderer({
      canvas: this.canvas,
      alpha: true,
      antialias: true,
      powerPreference: 'low-power',
      preserveDrawingBuffer: false,
    });

    this.renderer.setClearColor(0x000000, 0); // Pure transparency
    // On CPU WebGL, supersampling quadruples the work on top of MSAA.
    // Use the large-surface cap on those devices and retain full detail on GPUs.
    const gl = this.renderer.getContext();
    const info = gl.getExtension('WEBGL_debug_renderer_info');
    const device = info && gl.getParameter(info.UNMASKED_RENDERER_WEBGL);
    this.softwareRenderer = /swiftshader|llvmpipe|softpipe|basic render driver|software rasterizer/i.test(device || '');
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.05;
  }

  _initCamera() {
    // A parallel projection preserves the edge anchor independently of knee depth.
    this.camera = new THREE.OrthographicCamera();
    this.scene.add(this.camera);
  }

  _initLights() {
    const ambientLight = new THREE.AmbientLight(0xffffff, 0.90);
    this.scene.add(ambientLight);

    const keyLight = new THREE.DirectionalLight(0xffffff, 1.16);
    keyLight.position.set(1.2, 2.2, 1.8);
    this.scene.add(keyLight);

    const rimLight = new THREE.DirectionalLight(0x5cb8e8, 0.55);
    rimLight.position.set(-1.8, 1.8, -1.2);
    this.scene.add(rimLight);

    const groundLight = new THREE.DirectionalLight(0x2d323f, 0.28);
    groundLight.position.set(0.0, -1.5, 0.5);
    this.scene.add(groundLight);
  }

  _initLookAtTarget() {
    this.lookAtTarget = new THREE.Object3D();
    this.lookAtTarget.position.set(0.0, 1.35, 2.0);
    this.eyeOrigin = new THREE.Group();
    this.eyeOrigin.add(this.lookAtTarget);
    this.scene.add(this.eyeOrigin);
  }

  _createLoader() {
    const manager = new THREE.LoadingManager();
    manager.setURLModifier((url) => {
      if (SAFE_LOADER_URI.test(url)) return url;
      throw new Error('Заблокирована внешняя сетевая ссылка внутри VRM.');
    });
    const loader = new GLTFLoader(manager);
    loader.register((parser) => new VRMLoaderPlugin(parser));
    return loader;
  }

  _finalizeGltf(gltf) {
    const vrm = gltf.userData.vrm;
    if (!vrm?.humanoid) {
      VRMUtils.deepDispose?.(gltf.scene);
      throw new Error('В загруженном VRM отсутствует гуманоидный скелет.');
    }
    if (this.vrm) {
      this.seat?.dispose();
      this.scene.remove(this.vrm.scene);
      VRMUtils.deepDispose?.(this.vrm.scene);
    }
    this.vrm = vrm;
    this.frames.clear();
    VRMUtils.rotateVRM0(vrm);
    VRMUtils.removeUnnecessaryVertices(gltf.scene);
    if (VRMUtils.combineSkeletons) VRMUtils.combineSkeletons(gltf.scene);
    else VRMUtils.removeUnnecessaryJoints?.(gltf.scene);
    this.seat = this.options.builtInWhite ? whiteSeat(vrm) : null;
    this.outlines.clear();
    vrm.scene.traverse((obj) => {
      if (!obj.isMesh) return;
      obj.frustumCulled = false;
      for (const mat of Array.isArray(obj.material) ? obj.material : [obj.material]) {
        if (mat?.visible && mat.isOutline && mat.outlineWidthMode === 'worldCoordinates') this.outlines.add(mat);
      }
    });
    if (vrm.lookAt) vrm.lookAt.target = this.lookAtTarget;
    this.scene.add(vrm.scene);
    this.walkRig = new WalkRig(vrm);
    this.setPose(this.pose);
    this.isLoaded = true;
    this.emit('loaded', { vrm, scene: this.scene });
    return vrm;
  }

  async loadBuffer(input) {
    try {
      validateVrmBuffer(input);
      const buffer = input instanceof ArrayBuffer
        ? input
        : input.buffer.slice(input.byteOffset, input.byteOffset + input.byteLength);
      const loader = this._createLoader();
      const gltf = await loader.parseAsync(buffer, '').catch(cause => {
        throw new Error('Не удалось прочитать данные модели VRM. Проверьте файл.', { cause });
      });
      this.emit('progress', { percent: 100, loaded: buffer.byteLength, total: buffer.byteLength });
      return this._finalizeGltf(gltf);
    } catch (error) {
      this.emit('error', error);
      throw error;
    }
  }

  async loadModel(source = null) {
    try {
      if (source instanceof ArrayBuffer || ArrayBuffer.isView(source)) {
        return await this.loadBuffer(source);
      }
      if (typeof Blob !== 'undefined' && source instanceof Blob) {
        return await this.loadBuffer(await source.arrayBuffer());
      }
      const modelUrl = source || this.options.modelUrl;
      const parsed = new URL(modelUrl, window.location.href);
      if (parsed.origin !== window.location.origin) {
        throw new Error('Загрузка VRM со сторонних адресов запрещена.');
      }
      const response = await fetch(parsed.href);
      if (!response.ok) {
        throw new Error(`Не удалось загрузить VRM (${response.status}).`);
      }
      const buffer = await response.arrayBuffer();
      return await this.loadBuffer(buffer);
    } catch (error) {
      this.emit('error', error);
      throw error;
    }
  }

  setPose(name) {
    const next = poseForModel(name);
    if (next === this.pose && this.frames.has(next)) return;
    this.pose = next;
    if (!this.vrm) return;
    const sitting = next === 'sitting';
    this.walkRig?.reset();
    this.seat?.set(sitting);
    applyPose(this.vrm, sitting, Boolean(this.seat));
    if (!this.frames.has(next)) {
      const frame = this.frames.get(sitting ? 'sitting' : 'standing') || measurePose(this.vrm, sitting);
      this.frames.set(next, frame);
      if (!sitting) this.frames.set('standing', frame);
    }
    const { eye, bounds } = this.frames.get(next);
    if (eye) {
      // The controller speaks in a shared 1.35-high gaze space for 2D, 2.5D and 3D.
      const scale = (bounds.max.y - bounds.min.y) / 1.6;
      this.eyeOrigin.scale.setScalar(scale);
      this.eyeOrigin.position.copy(eye).y -= 1.35 * scale;
      this.eyeOrigin.updateMatrixWorld(true);
    }
    this.resize();
  }

  resize() {
    const width = this.canvas.clientWidth;
    const height = this.canvas.clientHeight;
    if (!width || !height) return;

    const frame = this.frames.get(this.pose);
    if (frame) this.feetRatio = framePose(this.camera, width / height, frame);
    // Subpixel MToon backfaces flicker as isolated dark dots on light hair.
    // Re-evaluate after each pose or size change so visible outlines survive.
    const pxPerUnit = height / (this.camera.top - this.camera.bottom);
    for (const mat of this.outlines) mat.visible = mat.outlineWidthFactor * pxPerUnit >= .5;

    if (this.renderer) {
      // Keep the original 1.25 cap on large 3D surfaces. Small desktop
      // figures have room for extra samples within the same GPU budget.
      const cap = Math.min(this.options.maxPixelRatio, !this.softwareRenderer && width * height <= 200000 ? 2 : 1.25);
      const pixelRatio = renderScale(width, height, cap);
      if (pixelRatio !== this.renderer.getPixelRatio()) this.renderer.setPixelRatio(pixelRatio);
      this.renderer.setSize(width, height, false);
    }
  }

  hitHead(x, y) {
    const b = this.headBounds;
    if (!b) return undefined;
    return ((x-b.x)/b.rx)**2 + ((y-b.y)/b.ry)**2 <= 1;
  }

  poke(interaction) {
    this.nod = .78;
    this.pet = interaction === 'pet';
  }

  render(deltaTime, cues) {
    if (this.vrm) {
      this.walkRig?.update(deltaTime, this.pose, this.direction, Number.isFinite(cues?.waveStartedAt));
      const head = this.vrm.humanoid.getNormalizedBoneNode('head');
      if (this.nod > 0 && head) {
        const {x,z} = head.rotation;
        this.nod = Math.max(0, this.nod - deltaTime);
        const beat = Math.sin(Math.PI*this.nod/.78);
        head.rotation.x += beat * (this.pet ? .09 : .14);
        head.rotation.z += beat * (this.pet ? -.18 : .06);
        try { this.vrm.update(deltaTime); }
        finally { head.rotation.x=x; head.rotation.z=z; }
      } else this.vrm.update(deltaTime);
      if (head) {
        const p = head.getWorldPosition(this.headPoint);
        const height = this.camera.top - this.camera.bottom;
        const box = this.frames.get('standing')?.bounds;
        const radius = (box ? box.max.y - box.min.y : height) * .115;
        p.y += radius*.46;
        p.project(this.camera);
        this.headBounds = { x: .5 + p.x*.5, y: .5 - p.y*.5,
          rx: radius/(this.camera.right-this.camera.left), ry: radius/height };
      }
    }
    if (this.renderer && this.scene && this.camera) {
      this.renderer.render(this.scene, this.camera);
    }
  }

  on(event, handler) {
    if (!this.listeners.has(event)) {
      this.listeners.set(event, []);
    }
    this.listeners.get(event).push(handler);
  }

  emit(event, data) {
    const handlers = this.listeners.get(event) || [];
    for (const h of handlers) {
      try {
        h(data);
      } catch (err) {
        console.error(`Error in VRMViewer listener for ${event}:`, err);
      }
    }
  }
}
