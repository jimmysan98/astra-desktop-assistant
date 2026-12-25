const MathUtils = {
  clamp: (n, min, max) => Math.max(min, Math.min(n, max)),
  lerp: (a, b, t) => a + (b - a) * t,
};
import { AstraWebSocket, onPywebviewReady } from '../shared/ws_client.mjs';
import { AvatarCues, screenPointToGaze, positionTaskbarSeat } from './avatar_motion.mjs';
import { LipsyncController } from './lipsync.js';
import { characterState, KUJIRA, loadCharacter } from './character.mjs';
import { anchorPose, poseForModel, seatInstead, validAnchor, validPose } from './locomotion.mjs';
import { bindInteractions } from './interactions.mjs';
import { bindPCBar } from './pc_bar.mjs';

const ANIMATED_BONES = ['head', 'neck', 'chest', 'spine'];
const VALID_KINDS = new Set(['3d', '2.5d', '2d']);
const IDLE_FRAME_MS = 1000 / 15;
const ACTIVE_FRAME_MS = 1000 / 60;
const randomBlinkInterval = () => 3 + Math.random() * 3;

class AvatarController {
  constructor() {
    this.container = document.getElementById('app-container');
    this.canvas = document.getElementById('avatar-canvas');
    this.dragHandle = document.getElementById('drag-handle');
    this.statusDot = document.querySelector('#status-badge .status-dot');
    this.statusLabel = document.getElementById('status-label');
    this.recoverButton = document.getElementById('recover-model');
    this.loadingOverlay = document.getElementById('loading-overlay');

    this.lipsync = new LipsyncController();
    this.bones = {};
    this.baseRotations = {};
    this.targetGaze = { x: 0, y: 0 };
    this.currentGaze = { x: 0, y: 0 };
    this.lastLocalMovement = -Infinity;
    this.hasGlobalCursor = false;
    this.blinkIn = randomBlinkInterval();
    this.blinkElapsed = null;
    this.doubleBlinkPending = false;

    this.pose = 'standing';
    this.seatLift = 0;
    this.anchor = 'free';
    this.direction = -1;
    this.overlayHidden = false;
    this.overlayHotkey = 'Alt+Z';
    this.customFile = null;

    this.isReady = false;
    this.modelLoadedCallbacks = [];
    this.fullscreen = false;
    this.pageHidden = false;
    this.frameId = null;
    this.frameTimer = null;
    this.pcBar = bindPCBar(this);
    this.lastFrameAt = null;
    this.activeUntil = -Infinity;
    this.nextActiveFrame = -Infinity;
    this.elapsed = 0;
    this.draw = this.draw.bind(this);

    this.stream = new AstraWebSocket({
      role: 'avatar',
      getConfig: () => this.api.get_ws_config(),
      onMessage: (message) => this.receive(message),
      onBinary: (buffer) => {
        if (this.lipsync.receive(buffer)) this.boostRendering(460);
      },
      onState: (connection) => {
        if (connection === 'ready') {
          if (this.api?.get_avatar) this.syncCharacter();
          this.pcBar.sync();
        }
        if (connection !== 'ready') {
          this.hasGlobalCursor = false;
          this.lipsync.resetStream();
          this.pcBar.clearCaption();
        }
        this.updateBadge();
      },
    });

    this.loading = Promise.resolve();
    this.exposeBridgeApi();
    this.setupEvents();
    if (!this.api) this.fallbackStart = setTimeout(() => this.loadModel(KUJIRA), 2000);
  }

  loadModel(state) {
    // Keep one in-flight load and the newest requested state. Superseded
    // choices never allocate a WebGL renderer or decode another texture set.
    this.pendingModel = characterState(state);
    if (this.switching) return this.loading;
    this.switching = true;
    this.loading = Promise.resolve().then(async () => {
      try {
        while (this.pendingModel) {
          const next = this.pendingModel;
          this.pendingModel = null;
          await this.switchCharacter(next);
        }
      } finally {
        this.switching = false;
      }
    });
    return this.loading;
  }

  _captureAnimatedBones(vrm) {
    this.bones = {};
    this.baseRotations = {};
    for (const name of ANIMATED_BONES) {
      const bone = vrm?.humanoid?.getNormalizedBoneNode(name);
      if (!bone) continue;
      this.bones[name] = bone;
      this.baseRotations[name] = bone.rotation.clone();
    }
  }

  async switchCharacter(state) {
    const nextKind = VALID_KINDS.has(state?.kind) ? state.kind : '3d';
    const nextFile = state?.customFile ?? null;
    if (
      this.isReady
      && nextKind === this.viewer?.kind
      && (state?.model || null) === this.viewer?.model
      && this.custom === state?.custom
      && this.customFile === nextFile
    ) {
      if (state?.pose) this.setPose(state.pose);
      return;
    }
    this.isReady = false;
    this._lastError = null;
    this.pcBar.hide();
    this.interactions?.closeMenu(false);
    this.recoverButton.hidden = true;
    this.custom = state?.custom;
    this.customFile = nextFile;
    if (validPose(state?.pose)) {
      this.pose = state.pose;
    }
    if (this.frameId !== null) cancelAnimationFrame(this.frameId);
    clearTimeout(this.frameTimer);
    this.frameId = this.frameTimer = this.lastFrameAt = null;
    this.viewer?.dispose();
    this.viewer = this.cues = null;
    this.bones = {};
    this.baseRotations = {};
    this.loadingOverlay.hidden = false;
    try {
      this.viewer = await loadCharacter(this.canvas, { ...state, kind: nextKind, pose: this.pose, direction: this.direction });
      this.pose = poseForModel(this.pose, nextFile ? null : this.viewer.model);
      this.positionSeat();
      if (nextFile || this.viewer.model !== 'kujira') this.anchor = seatInstead(this.anchor);
      this.viewer.setPose?.(this.pose);
      this.viewer.direction = this.direction;
      const vrm = this.viewer.vrm;
      this._captureAnimatedBones(vrm);

      this.cues = new AvatarCues(vrm);
      this.lastGoodModel = state;
      this.isReady = true;
      if (this.lastCue) this.cues.receive(this.lastCue.message, this.lastCue.now);
      this.lastCue = null;
      for (const callback of this.modelLoadedCallbacks.splice(0)) {
        try {
          callback(vrm);
        } catch (error) {
          console.error('Avatar model callback failed', error);
        }
      }
    } catch (error) {
      console.error('Avatar model initialization failed', error);
      this._lastError = error.message;
    } finally {
      this.loadingOverlay.hidden = true;
      this.updateBadge();
      this.syncVisibility();
    }
  }

  setPose(pose) {
    // Overlay sync can arrive before the character assets finish decoding.
    const next = this.viewer ? poseForModel(pose, this.customFile ? null : this.viewer.model)
      : validPose(pose) ? pose : 'standing';
    if (this.pose === next && this.viewer?.pose === next) return;
    this.pose = next;
    this.positionSeat();
    if (!this.viewer || !this.isReady) return;
    this.viewer.setPose?.(next);
    this._captureAnimatedBones(this.viewer.vrm);
    this.boostRendering(600);
  }

  positionSeat() {
    positionTaskbarSeat(this.container, this.customFile ? null : this.viewer?.model,
      this.pose === 'sitting' ? this.seatLift : 0);
  }

  applyOverlayState(detail) {
    if (!detail || typeof detail !== 'object') return;
    const oldHeight = this.barHeight;
    if (Number.isFinite(detail.bar_height)) this.barHeight = Math.max(38, Math.min(318, detail.bar_height));
    if (typeof detail.command_bar === 'boolean') this.commandBar = detail.command_bar;
    if (typeof detail.bar_visible === 'boolean') this.barVisible = detail.bar_visible;
    if ('seat_lift' in detail || 'viewport' in detail || detail.pose && detail.pose !== 'sitting') {
      this.seatLift = detail.seat_lift ?? 0;
      this.positionSeat();
    }
    if ('viewport' in detail) {
      const rect = detail.viewport;
      const [x,y,w,h] = Array.isArray(rect) && rect.length === 4 &&
        rect.every(n => Number.isFinite(n) && n >= 0 && n <= 1) ? rect : [0,0,1,1];
      const key = rect ? [x,y,w,h].join(',') : 'auto';
      if (key !== this.viewportKey) {
        this.viewportKey = key;
        Object.assign(this.container.style, rect ? {
          left: x*100+'%', top:y*100+'%', width:w*100+'%', height:h*100+'%',
        } : { left: '', top: '', width: '', height: '' });
        this.viewer?.resize();
      }
    }
    if (oldHeight !== this.barHeight) this.pcBar?.fitCaption();
    if (validAnchor(detail.anchor)) {
      this.anchor = this.viewer && (this.viewer.model !== 'kujira' || this.customFile)
        ? seatInstead(detail.anchor) : detail.anchor;
    }
    if (detail.direction === -1 || detail.direction === 1) {
      this.direction = detail.direction;
      if (this.viewer) this.viewer.direction = this.direction;
    }
    if (typeof detail.visible === 'boolean') this.overlayHidden = !detail.visible;
    if (typeof detail.fullscreen === 'boolean') this.fullscreen = detail.fullscreen;
    if (typeof detail.hotkey === 'string' && detail.hotkey.trim()) {
      this.overlayHotkey = detail.hotkey.trim();
    }
    if (validPose(detail.pose)) {
      this.setPose(detail.pose);
    } else if (detail.anchor) {
      this.setPose(anchorPose(detail.anchor));
    }
    this.syncVisibility();
    this.updateBadge();
  }

  async syncCharacter() {
    try {
      const state = await this.api?.get_avatar?.() || KUJIRA;
      this.loadModel(state);
      const ov = await this.api?.get_overlay_state?.();
      if (ov) this.applyOverlayState(ov);
    } catch {
      this.loadModel(KUJIRA);
    }
  }

  setupEvents() {
    this.recoverButton.addEventListener('click', () => {
      const previous = this.lastGoodModel || KUJIRA;
      this.lastGoodModel = null;
      this.loadModel({ ...previous, pose: this.pose });
    });
    onPywebviewReady((api) => {
      clearTimeout(this.fallbackStart);
      this.api = api;
      this.pcBar.sync();
      this.syncCharacter();
      if (api?.get_ws_config && !this.pageHidden) this.stream.start();
    });

    window.addEventListener('astra-overlay', ({ detail }) => this.applyOverlayState(detail));

    document.addEventListener('visibilitychange', () => this.syncVisibility());
    window.addEventListener('pagehide', () => {
      this.pageHidden = true;
      this.stream.stop();
      this.syncVisibility();
    });
    window.addEventListener('pageshow', () => {
      this.pageHidden = false;
      if (this.api?.get_ws_config) this.stream.start();
      this.syncVisibility();
    });

    window.addEventListener('mousemove', (event) => {
      if (this.hasGlobalCursor) return;
      const rect = this.canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      this.setLocalGaze(
        (event.clientX - rect.left) / rect.width * 2 - 1,
        1 - (event.clientY - rect.top) / rect.height * 2,
      );
    });
    window.addEventListener('mouseleave', () => {
      if (!this.hasGlobalCursor) this.setLocalGaze(0, 0);
    });

    this.dragHandle.addEventListener('dblclick', async () => {
      try {
        await this.api?.toggle_click_through?.(true);
      } catch (error) {
        console.error('Could not enable click-through', error);
      }
    });
    this.interactions = bindInteractions(this);
  }

  receive(message) {
    switch (message.type) {
      case 'avatar.state': {
        // The compact shell owns visibility for both surfaces. Cursor events
        // must not hide one half of the pair on a borderless desktop.
        if (!this.commandBar && typeof message.fullscreen === 'boolean' && this.fullscreen !== message.fullscreen) {
          this.fullscreen = message.fullscreen;
          this.syncVisibility();
        }
        if (message.pose || message.anchor || message.hotkey) {
          this.applyOverlayState(message);
        }
        if (!Number.isFinite(message.x) || !Number.isFinite(message.y) || this.container.hidden) break;

        const rect = this.canvas.getBoundingClientRect();
        if (!rect.width || !rect.height) break;
        const nextGaze = screenPointToGaze(message, window, rect, window.devicePixelRatio || 1);
        if (Math.abs(nextGaze.x - this.targetGaze.x) + Math.abs(nextGaze.y - this.targetGaze.y) > 0.005) {
          this.targetGaze = nextGaze;
          this.boostRendering(450);
        }
        this.hasGlobalCursor = true;
        break;
      }
      case 'avatar.overlay':
        if (message.caption) this.pcBar.caption(message.caption);
        else if (message.controls) this.pcBar.update(message.controls);
        else this.applyOverlayState(message);
        break;
      case 'avatar.cue':
        if (VALID_KINDS.has(message.kind)) {
          this.loadModel(message);
          break;
        }
        if (validPose(message.pose)) {
          this.setPose(message.pose);
        }
        if (this.cues) {
          this.cues.receive(message);
          this.boostRendering(2850);
        } else {
          this.lastCue = { message, now: performance.now() };
        }
        break;
    }
  }

  updateBadge() {
    this.statusDot.classList.toggle('loading', !this.isReady && !this._lastError);
    this.statusDot.classList.toggle('offline', this.stream.state !== 'ready');
    this.statusDot.classList.toggle('failed', Boolean(this._lastError));
    this.recoverButton.hidden = !this._lastError;
    this.recoverButton.textContent = this.lastGoodModel ? 'Вернуть персонажа' : 'Показать Астру';
    const hk = this.overlayHotkey || 'Alt+Z';
    if (this.dragHandle) {
      this.dragHandle.title = `Astra Avatar — Перетащить окно · Скрыть: ${hk} (двойной клик: сквозные клики)`;
    }
    if (this._lastError) {
      this.statusLabel.textContent = 'Ошибка загрузки модели';
    } else if (!this.isReady) {
      this.statusLabel.textContent = 'Загрузка Астры…';
    } else {
      const base = this.stream.state === 'ready' ? 'Астра готова' : 'Ожидание подключения';
      this.statusLabel.textContent = `${base} · ${hk}`;
    }
  }

  syncVisibility() {
    const hidden = document.hidden || this.pageHidden || this.fullscreen || this.overlayHidden;
    this.container.hidden = hidden;
    if (hidden) {
      this.pcBar.hide();
      this.interactions?.closeMenu(false);
      if (this.frameId !== null) cancelAnimationFrame(this.frameId);
      clearTimeout(this.frameTimer);
      this.frameId = null;
      this.frameTimer = null;
      this.lastFrameAt = null;
      this.nextActiveFrame = -Infinity;
      this.lipsync.silence();
      return;
    }

    if (this.isReady && this.frameId === null && this.frameTimer === null) {
      this.viewer.resize();
      this.scheduleDraw();
    }
  }

  boostRendering(duration) {
    this.activeUntil = Math.max(this.activeUntil, performance.now() + duration);
    clearTimeout(this.frameTimer);
    this.frameTimer = null;
    this.scheduleDraw();
  }

  scheduleDraw() {
    if (!this.isReady || this.container.hidden || this.frameId !== null || this.frameTimer !== null) return;
    const now = performance.now();
    const interval = this.pose === 'walking' ? 1000 / 30 : IDLE_FRAME_MS;
    const idleDelay = now < this.activeUntil || this.lastFrameAt === null ? 0 : this.lastFrameAt + interval - now;
    if (idleDelay <= 0) {
      this.frameId = requestAnimationFrame(this.draw);
    } else {
      this.frameTimer = setTimeout(() => {
        this.frameTimer = null;
        if (!this.container.hidden) this.frameId = requestAnimationFrame(this.draw);
      }, idleDelay);
    }
  }

  draw(now) {
    this.frameId = null;
    if (this.container.hidden) return;
    if (now < this.activeUntil) {
      if (now + 0.5 < this.nextActiveFrame) {
        this.scheduleDraw();
        return;
      }
      if (now - this.nextActiveFrame > ACTIVE_FRAME_MS) this.nextActiveFrame = now;
      this.nextActiveFrame += ACTIVE_FRAME_MS;
    } else {
      this.nextActiveFrame = -Infinity;
    }

    const deltaTime = this.lastFrameAt === null ? 1 / 60 : Math.min((now - this.lastFrameAt) / 1000, 0.1);
    this.lastFrameAt = now;
    this.elapsed += deltaTime;
    this.cues.update(deltaTime, now);
    this.updateGaze(deltaTime, now);
    this.updateBlink(deltaTime);
    this.lipsync.update(deltaTime, now);
    this.lipsync.applyToVRM(this.viewer.vrm, this.cues.surpriseMouth);
    this.viewer.render(deltaTime, this.cues);
    this.pcBar.position();
    this.scheduleDraw();
  }

  updateGaze(deltaTime, now) {
    if (!this.hasGlobalCursor && now - this.lastLocalMovement > 4000) this.targetGaze = { x: 0, y: 0 };
    const smoothing = 1 - Math.exp(-8 * deltaTime);
    const x = this.currentGaze.x = MathUtils.lerp(this.currentGaze.x, this.targetGaze.x, smoothing);
    const y = this.currentGaze.y = MathUtils.lerp(this.currentGaze.y, this.targetGaze.y, smoothing);
    const breathing = Math.sin(this.elapsed * 1.7);
    const sway = Math.sin(this.elapsed * 0.85);
    const { head, neck, chest, spine } = this.bones;
    const base = this.baseRotations;

    if (chest) {
      chest.rotation.x = base.chest.x + breathing * 0.022;
      chest.rotation.z = base.chest.z + sway * 0.009;
    }
    if (spine) {
      spine.rotation.y = base.spine.y + Math.cos(this.elapsed * 0.55) * 0.008;
      spine.rotation.x = base.spine.x + breathing * 0.012;
      spine.rotation.z = base.spine.z + sway * 0.006;
    }
    if (neck) {
      neck.rotation.y = base.neck.y + x * 0.16;
      neck.rotation.x = base.neck.x - y * 0.10;
    }
    if (head) {
      head.rotation.y = base.head.y + x * 0.29;
      head.rotation.x = base.head.x - y * 0.18 - breathing * 0.008 - this.cues.surpriseMouth * 0.15;
      head.rotation.z = base.head.z - x * 0.06;
    }
    this.viewer.lookAtTarget.position.set(x * 0.85, 1.35 + y * 0.45, 2);
  }

  updateBlink(deltaTime) {
    if (this.blinkElapsed === null) {
      this.blinkIn -= deltaTime;
      if (this.blinkIn > 0) return;
      this.blinkElapsed = 0;
    }

    // Keep the short eyelid motion smooth even during the 15 Hz idle loop.
    if (this.blinkElapsed === 0) {
      this.activeUntil = Math.max(this.activeUntil, performance.now() + 240);
      deltaTime = Math.min(deltaTime, 1 / 60);
    }
    this.blinkElapsed += deltaTime;
    const t = this.blinkElapsed;
    let weight = 0;
    if (t < 0.075) {
      weight = (t / 0.075) ** 2;
    } else if (t < 0.185) {
      weight = (1 - (t - 0.075) / 0.11) ** 2;
    } else {
      this.blinkElapsed = null;
      this.doubleBlinkPending = !this.doubleBlinkPending && Math.random() < 0.04;
      this.blinkIn = this.doubleBlinkPending ? 0.12 : randomBlinkInterval();
    }
    this.viewer.vrm.expressionManager?.setValue('blink', weight);
  }

  setLocalGaze(x, y) {
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;
    this.targetGaze = { x: MathUtils.clamp(x, -1, 1), y: MathUtils.clamp(y, -1, 1) };
    this.lastLocalMovement = performance.now();
    this.boostRendering(450);
  }

  exposeBridgeApi() {
    window.avatar = {
      isReady: () => this.isReady,
      setExpression: (name, weight = 1) => this.viewer?.vrm?.expressionManager?.setValue(name, weight),
      setGaze: (x, y) => this.setLocalGaze(x, y),
      getGaze: () => ({ ...this.currentGaze }),
      setPose: (pose) => this.setPose(pose),
      getPose: () => this.pose,
      getOverlayState: () => ({ anchor: this.anchor, pose: this.pose, hotkey: this.overlayHotkey,
        kind: this.viewer?.kind || '3d', model: this.viewer?.model || null, direction: this.direction }),
      loadCustomFile: (file, kind = '3d') => this.loadModel({ kind, customFile: file, pose: this.pose }),
      getLipsyncWeights: () => this.lipsync.getWeights(),
      onModelLoaded: (callback) => {
        if (this.isReady) callback(this.viewer.vrm);
        else this.modelLoadedCallbacks.push(callback);
      },
      getViewer: () => this.viewer,
      getLipsync: () => this.lipsync,
    };
  }
}

document.addEventListener('DOMContentLoaded', () => {
  window.avatarController = new AvatarController();
});
