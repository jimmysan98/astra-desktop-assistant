# Project: Astra Desktop Assistant

## Architecture
Clean-room implementation of Astra (referencing https://knice.tech/) as a daily-active Windows desktop personal assistant.

### Architecture Overview
1. **Low-Level Core System Engine (`/core`)**:
   - High-performance Rust crate (`astra_core`) with MSVC Windows compilation.
   - Global hotkey management via Windows API (`RegisterHotKey` in dedicated message loop thread, default Ctrl+Alt+A).
   - System tray icon via Windows Shell API (`Shell_NotifyIconW`, hidden top-level window handling `TaskbarCreated`, context menu).
   - Real-time hardware telemetry: CPU & RAM metrics via `sysinfo` / Win32, multi-tier GPU provider (NVML `nvml.dll` primary, Windows PDH counters fallback, DXGI VRAM query).
   - Audio capture & VAD: WASAPI stream capture via `cpal`, lock-free SPSC ring buffer, 16 kHz decimation, adaptive energy VAD.
   - Dual-binding interface: PyO3 ABI3 Limited API (`abi3-py38` targeting `python3.dll`) + `extern "C"` DLL exports with Python `ctypes` wrapper (`core_ffi.py`).

2. **Application Shell & Window Orchestration (`/app`)**:
   - Python 3 `pywebview` orchestration hosting Edge Chromium / WebView2.
   - Dual-window architecture:
     * Avatar overlay: frameless, transparent background (`DefaultBackgroundColor = Transparent`), always-on-top, configurable click-through (`WS_EX_TRANSPARENT | WS_EX_LAYERED`).
     * Dashboard: main window displaying assistant tools, configuration, and flow editor.
   - Central Python message bus (`bridge.py`) routing UI calls to Rust system functions and telemetry polling.
   - Automation scenario executor (`flow_engine.py`): asynchronous DAG runner executing trigger-condition-action workflow graphs.

3. **3D VRM Avatar Presentation & Real-time Animation (`/ui/avatar`)**:
   - HTML5 Canvas with Three.js (r169+) and `@pixiv/three-vrm` (v3.3.4).
   - Bundled open-source VRM character model asset matching Astra aesthetic (ash-lilac hair, anime features, blend shapes `aa`, `ih`, `ou`, `blink`, `lookAt`).
   - Continuous idle animation: harmonic spine/chest breathing sway.
   - Procedural eye blinking with randomized intervals.
   - Mouse gaze tracking: real-time cursor coordinate tracking lerping head/neck bones.
   - Real-time speech lipsync: Web Audio API FFT analyzer driving VRM mouth expressions (`aa`, `ih`, `ou`) synchronized with TTS audio.

4. **Dark Minimalist Dashboard & Visual Flow Editor UI (`/ui/dashboard`)**:
   - Knice.tech Clay neumorphic design tokens (`#121418` obsidian base, `#1a1d24` surface, `#5cb8e8` cyan accent).
   - Widget cards:
     * Task lists ("Продукты", "Планы") with interactive completion and progress bars.
     * Quick notes (paper sticky styling).
     * Calendar events timeline.
     * Weather display with current temperature (+18°) and forecast pills.
     * Real-time hardware telemetry gauges (CPU %, RAM %, GPU %) polled via bridge.
     * Assistant chat dialog with messaging interface.
   - Visual node-based workflow editor (`flow_editor.html`, `flow_editor.js`): SVG canvas, draggable trigger/action/condition nodes, bezier edge routing, add/delete edge controls, serialized DAG JSON.

5. **Speech Synthesis (TTS) & Audio Pipeline (`/app` & `/ui`)**:
   - Client (`voice_studio.py`) with 3-tier fallback:
     * Tier 1: Voice Studio / Fish Audio cloud API.
     * Tier 2: Neural `edge-tts` (`ru-RU-SvetlanaNeural`).
     * Tier 3: Offline Windows SAPI via `pyttsx3` (`Microsoft Irina Desktop - Russian`) or synthetic PCM audio generator.
   - Base64 Data URI audio streaming to UI layer with amplitude and frequency band extraction for lipsync.

6. **Unified Jarvis Offline Engine & System Automation (`/app/jarvis_engine.py` & `/resources`)**:
   - Integrated offline voice assistant capabilities from [Priler/jarvis](https://github.com/Priler/jarvis):
     * **100% Offline Speech-to-Text (STT)**: Embedded Russian acoustic model (`vosk-model-small-ru-0.22`) with `vosk` and `sounddevice` real-time microphone stream.
     * **Authentic Jarvis Voice Packs**: Iron Man sound lines (`jarvis-howdy`, `jarvis-remaster`, `jarvis-og`) with cues (`ok`, `reply`, `greetings`, `jokes`, `game_mode`, `thanks`).
     * **Windows Native Automation**: Volume mute/up/down/set, session lock, empty recycle bin, launch task manager, snipping tool screenshot, minimize all windows, browser/YouTube open, calculator.
     * **Intent Classifier**: Natural language phrase understanding with Russian grammar patterns.
     * **Persona Switching**: Seamless toggle between Astra (Anime 3D), Jarvis (Iron Man AI), and Hybrid modes.

7. **Build & Launch Automation (`/scripts`)**:
   - Windows PowerShell and batch launch scripts (`run.ps1`, `run.bat`, `build_core.ps1`, `build_core.bat`).
   - Automated compile, dependency resolution, and launching of dual windows.

---

## Code Layout
```
astra_assistant/
├── core/                           # Rust low-level system core crate
│   ├── Cargo.toml
│   ├── src/
│   │   ├── lib.rs                  # PyO3 module and C-FFI exports
│   │   ├── hotkey.rs               # Win32 RegisterHotKey message loop thread
│   │   ├── tray.rs                 # Shell_NotifyIconW & context menu
│   │   ├── telemetry.rs            # CPU, RAM, NVML/PDH GPU telemetry
│   │   ├── audio_vad.rs            # WASAPI audio capture & adaptive VAD
│   │   └── ffi.rs                  # C-compatible extern "C" bindings
│   └── tests/
│       └── core_tests.rs           # Rust native unit tests
├── app/                            # Python orchestration layer
│   ├── __init__.py
│   ├── main.py                     # Entry point & CLI launcher
│   ├── window_manager.py           # pywebview dual-window & click-through management
│   ├── bridge.py                   # Bidirectional JS-Python RPC bridge
│   ├── flow_engine.py              # Automation DAG scenario executor
│   ├── voice_studio.py             # TTS client with 3-tier fallback
│   ├── core_ffi.py                 # PyO3 / ctypes bindings wrapper
│   └── config.py                   # App settings, paths, hotkeys
├── ui/                             # User interface web assets
│   ├── avatar/                     # 3D VRM Avatar overlay window
│   │   ├── avatar.html
│   │   ├── avatar.js               # Canvas init & animation loop
│   │   ├── vrm_viewer.js           # Three.js + @pixiv/three-vrm loader & controller
│   │   ├── lipsync.js              # Web Audio API FFT & blend shape mapper
│   │   ├── style.css
│   │   └── assets/
│   │       └── models/
│   │           └── White_Haired_Girl.vrm # Optional personal model, omitted from source control
│   ├── dashboard/                  # Dashboard main window
│   │   ├── dashboard.html
│   │   ├── dashboard.js            # Widget state & bridge interactions
│   │   ├── flow_editor.html        # Visual node-based workflow editor
│   │   ├── flow_editor.js          # SVG canvas node/edge editor
│   │   ├── style.css               # Main styling & layout
│   │   └── clay.css                # Clay neumorphic design tokens
│   └── vendor/                     # Local vendored JS libraries
│       ├── three.module.js
│       ├── three-vrm.module.js
│       └── GLTFLoader.js
├── tests/                          # Automated verification test suite
│   ├── test_core_integration.py    # Telemetry, hotkeys, tray via Python
│   ├── test_bridge.py              # Python-JS bridge messaging tests
│   ├── test_flow_engine.py         # Flow engine DAG scenario tests
│   ├── test_tts_fallback.py        # TTS synthesis & audio format tests
│   └── test_e2e_runner.py          # Complete acceptance criteria runner
├── scripts/                        # Windows build and run scripts
│   ├── build_core.ps1
│   ├── build_core.bat
│   ├── run.ps1
│   └── run.bat
├── requirements.txt                # Python dependencies
└── README.md                       # Documentation & usage guide
```

---

## Feature Inventory
| # | Feature | Description | Milestone | Source |
|---|---------|-------------|-----------|--------|
| 1 | Rust Crate Setup & C-FFI/PyO3 Dual Binding | Compile Rust crate into cdylib targeting Python ABI3 + ctypes fallback | M1 | R1, R6 |
| 2 | Global Hotkey Thread & Ctrl+Alt+A Toggle | Win32 message loop thread with `RegisterHotKey` for Ctrl+Alt+A | M1 | R1 |
| 3 | System Tray Icon & Context Menu | Native `Shell_NotifyIconW` with hidden window, TaskbarCreated, show/hide/quit | M1 | R1 |
| 4 | CPU & RAM Telemetry Polling | Real-time CPU % and RAM metrics via sysinfo / Win32 | M1 | R1 |
| 5 | Multi-Tier GPU Telemetry Polling | Sub-millisecond NVML `nvml.dll` primary with Windows PDH 3D counters fallback | M1 | R1 |
| 6 | WASAPI Audio Capture & Adaptive VAD | WASAPI audio capture with lock-free ring buffer and adaptive energy VAD | M1 | R1 |
| 7 | Dual-Window Pywebview Shell | Avatar overlay (frameless, transparent, on-top) and Dashboard window | M2 | R2 |
| 8 | Win32 Click-Through Toggle | `SetWindowLongW` `WS_EX_TRANSPARENT` click-through toggle on avatar overlay | M2 | R2 |
| 9 | Bidirectional JS-Python Bridge | Routing UI calls to Rust system functions and push telemetry feeds | M2 | R2 |
| 10 | Flow Engine DAG Scenario Executor | `flow_engine.py` executing trigger-condition-action workflow graphs | M2 | R2 |
| 11 | VRM Model Bundling & Loading | Vendored Three.js + @pixiv/three-vrm loading open-source VRM asset | M3 | R3 |
| 12 | Avatar Idle Animation & Sway | Harmonic breathing and spine/chest sway animation loop | M3 | R3 |
| 13 | Procedural Eye Blinking | Randomized 3-6s interval blinking controlling VRM blink blendshape | M3 | R3 |
| 14 | Mouse Gaze & Head Tracking | Cursor coordinate tracking smoothly rotating head and neck bones | M3 | R3 |
| 15 | Real-time Speech Lipsync | Web Audio API FFT analysis dynamically actuating blendshapes `aa`, `ih`, `ou` | M3 | R3 |
| 16 | Dark Neumorphic Dashboard UI | Charcoal/obsidian clay design matching knice.tech aesthetic | M4 | R4 |
| 17 | Dashboard Widget Cards | Tasks ("Продукты", "Планы"), Notes, Calendar, Weather, Hardware Telemetry, Chat | M4 | R4 |
| 18 | Visual Node-Based Flow Editor | SVG canvas editor (`flow_editor.html`, `flow_editor.js`) connecting DAG nodes | M4 | R4 |
| 19 | Voice Studio / Cloud TTS Integration | Synthesis client connecting to Voice Studio / Fish Audio API | M5 | R5 |
| 20 | Multi-Tier Offline TTS Fallback | Instant fallback to `edge-tts` / `pyttsx3` Windows SAPI / synthetic stream | M5 | R5 |
| 21 | Audio Streaming to UI Layer | Base64 Data URI audio streaming directly into Web Audio / HTML5 Audio | M5 | R5 |
| 22 | Windows Build & Run Scripts | PowerShell and Batch scripts (`build_core.ps1`, `run.ps1`, etc.) | M6 | R6 |
| 23 | Automated Acceptance & E2E Test Suite | Comprehensive test suite verifying all 7 acceptance criteria | M7 | Acceptance Criteria |

---

## Milestones
| # | Name | Scope | Dependencies | Status |
|---|------|-------|-------------|--------|
| M1 | Rust System Core Engine | Features 1-6: `astra_core` crate, hotkeys, tray, telemetry, VAD, PyO3/C-FFI | none | DONE |
| M2 | Python App Shell & Flow Engine | Features 7-10: pywebview dual-window, click-through, bridge, `flow_engine.py` | M1 interface | DONE |
| M3 | 3D VRM Avatar Presentation | Features 11-15: Three.js + @pixiv/three-vrm, VRM asset, idle sway, blinking, gaze, lipsync | none (runs in browser/canvas) | DONE |
| M4 | Dashboard & Visual Flow Editor | Features 16-18: Clay UI, widget cards, `flow_editor.html` & `flow_editor.js` | none (runs in browser) | DONE |
| M5 | Speech Synthesis & Audio Pipeline | Features 19-21: `voice_studio.py` with 3-tier fallback, audio streaming to UI | none | DONE |
| M6 | Integration & Launch Automation | Feature 22: Windows launch scripts (`run.ps1`, `build_core.ps1`), requirements.txt | M1, M2, M3, M4, M5 | DONE |
| M7 | E2E Verification & Adversarial Hardening | Feature 23: Pass 100% E2E test suite (Tiers 1-4) + Tier 5 adversarial hardening | M1-M6, TEST_READY | DONE |

In parallel:
- **E2E Testing Track**: Requirements-driven, opaque-box test suite producing `TEST_INFRA.md` and `TEST_READY.md`.

---

## Interface Contracts

### Rust Core (`astra_core`) ↔ Python Orchestrator (`app/core_ffi.py`)
```python
# C-FFI / PyO3 signatures
def init_system() -> bool: ...
def shutdown_system() -> None: ...
def register_hotkey(modifiers: int, vk_code: int) -> int: ...
def unregister_hotkey(hotkey_id: int) -> bool: ...
def poll_hotkey_events() -> list[int]: ...
def setup_tray(title: str, icon_path: str | None) -> bool: ...
def poll_tray_events() -> list[str]: ...  # "toggle_overlay", "toggle_dashboard", "quit"
def get_hardware_metrics() -> dict[str, float]:  # {"cpu_percent": 12.5, "ram_percent": 45.2, "gpu_percent": 8.0}
def start_audio_capture() -> bool: ...
def stop_audio_capture() -> None: ...
def is_voice_active() -> bool: ...
def get_audio_level() -> float: ...
```

### Python Message Bridge (`app/bridge.py`) ↔ UI Windows (`avatar.html`, `dashboard.html`)
```json
// JS to Python (via pywebview window.pywebview.api)
window.pywebview.api.get_system_metrics() -> { "cpu": 15, "ram": 48, "gpu": 6 }
window.pywebview.api.toggle_click_through(enabled: boolean) -> boolean
window.pywebview.api.speak_text(text: string, voice_id: string | null) -> { "audio_url": "data:audio/mp3;base64,...", "phonemes": [...] }
window.pywebview.api.execute_flow(flow_json: object) -> { "success": true, "log": [...] }
window.pywebview.api.toggle_window(window_name: "avatar" | "dashboard") -> void

// Python to JS push events
window.dispatchEvent(new CustomEvent('astra-telemetry', { detail: { cpu: 15, ram: 48, gpu: 6 } }))
window.dispatchEvent(new CustomEvent('astra-hotkey', { detail: { action: "toggle" } }))
```

### Flow Engine JSON Contract (`flow_engine.py` ↔ `flow_editor.js`)
```json
{
  "id": "scenario_morning",
  "name": "Morning Assistant Briefing",
  "nodes": [
    { "id": "node_1", "type": "trigger", "category": "system", "action": "on_hotkey", "params": { "shortcut": "Ctrl+Alt+A" } },
    { "id": "node_2", "type": "action", "category": "telemetry", "action": "check_hardware", "params": {} },
    { "id": "node_3", "type": "action", "category": "speech", "action": "speak", "params": { "text": "Доброе утро! Все системы работают в штатном режиме." } }
  ],
  "edges": [
    { "from": "node_1", "to": "node_2", "handle": "default" },
    { "from": "node_2", "to": "node_3", "handle": "default" }
  ]
}
```
