# Astra Desktop Assistant

## Установка на Windows (для всех)

### Вариант 1 — Готовый установщик (рекомендуется)

1. Скачайте **`AstraSetup.exe`** со страницы [Releases](https://github.com/jimmysan98/astra-desktop-assistant/releases/latest).
2. Запустите `AstraSetup.exe` и пройдите мастер установки («Далее → Установить»). Python, Rust и зависимости **не нужны** — внутри уже есть всё: приложение, нативное ядро `astra_core`, 3D-модель `White_Haired_Girl`, 2.5D-персонаж Kujira, голосовые пакеты, Silero TTS v5.6, Silero VAD и Vosk.
3. Запускайте **Astra Assistant** с рабочего стола или из меню «Пуск». Удаление — через стандартную «Установку и удаление программ» Windows.

### Вариант 2 — Установка из исходников

1. Скачайте проект: зелёная кнопка **Code → Download ZIP** и распакуйте архив (например, в `C:\Astra`) или выполните `git clone https://github.com/jimmysan98/astra-desktop-assistant.git`.
2. Дважды щёлкните **`install.bat`**. Установщик сам:
   - поставит Python 3.13 x64 (через winget или с python.org), Microsoft Visual C++ Redistributable и WebView2 Runtime, если их нет;
   - создаст `.venv` и установит зависимости из [requirements-streaming.txt](requirements-streaming.txt) (первый раз 5–15 минут, около 2 ГБ);
   - скачает модели речи, которые не помещаются в GitHub: Silero TTS v5.6 (с проверкой SHA-256) и Vosk small ru 0.22;
   - создаст ярлык **Astra Assistant** на рабочем столе и в меню «Пуск» и выполнит самопроверку.
3. Запускайте Astra ярлыком или [run.bat](run.bat). Без интернета — [AstraOffline.bat](AstraOffline.bat).

Сборка `AstraSetup.exe` из исходников: `powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1`.

Требования: Windows 10/11 x64, ~4 ГБ свободного места, интернет на время установки. Повторный запуск `install.bat` безопасен и обновляет зависимости (например, после `git pull`). [uninstall.bat](uninstall.bat) удаляет `.venv`, модели и ярлыки; `uninstall.bat /all` удаляет также настройки и чаты.

Ключи облачных сервисов (DeepSeek, Fish Audio, ElevenLabs, Brave Search) в репозитории нет: каждый вводит свой ключ в настройках приложения, ключ шифруется Windows DPAPI в профиле пользователя. Настройки, чаты и память хранятся в `%USERPROFILE%\.astra_assistant` и в репозиторий не попадают.

В репозитории есть 3D-модель VRM `White_Haired_Girl`, 2.5D-персонаж Kujira ([лицензия и авторы](ui/avatar/assets/characters/CREDITS.md)), голосовые пакеты, wake-word модели, Silero VAD и предсобранное нативное ядро `core/astra_core.pyd` (Rust не нужен; пересборка — [scripts/build_core.ps1](scripts/build_core.ps1)). Голоса и режим без сети описаны в [docs/OFFLINE.md](docs/OFFLINE.md), функции — в [SOURCE_SETUP.md](SOURCE_SETUP.md).

> **A daily-active Windows desktop personal assistant featuring a Rust-backed system core, Python orchestration via pywebview, a Three.js 3D VRM avatar overlay, and a dark neumorphic widget dashboard.**
> Clean-room implementation referencing the design aesthetic and functional vision of [knice.tech](https://knice.tech/).

---

## 1. Overview & Architectural Philosophy

Astra Desktop Assistant is engineered as a hybrid high-performance native desktop application designed for Windows 10 and 11. It couples low-level systems programming in Rust with agile user interface orchestration in Python and modern web technologies (HTML5 Canvas, Three.js, Web Audio API, SVG).

```
+---------------------------------------------------------------------------------------+
|                                    ASTRA DESKTOP                                      |
+-------------------------------------------+-------------------------------------------+
|          3D VRM AVATAR OVERLAY            |             DASHBOARD & FLOWS             |
|   - Transparent, frameless, on-top        |   - Dark Clay neumorphic dashboard        |
|   - Three.js + @pixiv/three-vrm           |   - Hardware gauges, widgets, chat        |
|   - Idle sway, blink, mouse tracking      |   - SVG visual node workflow editor       |
|   - Real-time speech lipsync (aa/ih/ou)   |   - Clay design system tokens             |
+-------------------------------------------+-------------------------------------------+
|                               PYTHON ORCHESTRATION LAYER                              |
|   - pywebview Dual-Window Shell (Edge Chromium / WebView2 backend)                    |
|   - Central RPC Bridge (`bridge.py`) routing UI calls & telemetry push                |
|   - Automation Scenario Executor (`flow_engine.py`) for trigger-action DAGs           |
|   - Multi-Tier Speech Synthesis Client (`voice_studio.py` with 3-tier fallback)       |
|   - C-FFI / PyO3 wrapper (`core_ffi.py`) with automatic runtime fallback              |
+---------------------------------------------------------------------------------------+
|                               RUST CORE ENGINE (astra_core)                           |
|   - Global Hotkey Manager (Win32 message loop thread, default Ctrl+Alt+A)             |
|   - Windows Shell System Tray Icon (`Shell_NotifyIconW`, TaskbarCreated handler)      |
|   - Real-Time Telemetry: CPU %, RAM %, Dual-Tier GPU (NVML primary, PDH fallback)    |
|   - WASAPI Audio Capture & Adaptive Energy Voice Activity Detection (VAD)             |
|   - Dual Bindings: PyO3 ABI3 Limited API + extern "C" DLL exports                     |
+---------------------------------------------------------------------------------------+
```

---

## 2. Directory Structure

```
astra_assistant/
├── core/                           # Rust low-level system core crate
│   ├── Cargo.toml                  # Cargo manifest (cdylib, rlib, abi3-py38)
│   ├── src/
│   │   ├── lib.rs                  # PyO3 module definition and initialization
│   │   ├── hotkey.rs               # Win32 RegisterHotKey message loop thread
│   │   ├── tray.rs                 # Shell_NotifyIconW & context menu handling
│   │   ├── telemetry.rs            # CPU, RAM, NVML & PDH GPU telemetry collection
│   │   ├── audio_vad.rs            # WASAPI audio capture & adaptive energy VAD
│   │   └── ffi.rs                  # C-compatible extern "C" export signatures
│   └── tests/
│       └── core_tests.rs           # Rust unit tests
├── app/                            # Python application orchestration layer
│   ├── __init__.py                 # Package marker and version metadata
│   ├── main.py                     # Entry point, CLI parser, preflight diagnostics
│   ├── window_manager.py           # pywebview dual-window & click-through management
│   ├── bridge.py                   # Bidirectional JS-Python RPC bridge & telemetry thread
│   ├── flow_engine.py              # Asynchronous DAG workflow execution engine
│   ├── voice_studio.py             # TTS synthesis client with 3-tier fallback
│   ├── core_ffi.py                 # PyO3 / ctypes dynamic loading wrapper
│   └── config.py                   # App settings, paths, and default hotkeys
├── ui/                             # User interface web assets
│   ├── avatar/                     # 3D VRM Avatar overlay window
│   │   ├── avatar.html             # Transparent canvas container
│   │   ├── avatar.js               # Main render loop & coordinate tracking
│   │   ├── vrm_viewer.js           # Three.js + @pixiv/three-vrm loader & bone controller
│   │   ├── lipsync.js              # Web Audio API FFT analyzer & blend shape mapper
│   │   ├── style.css               # Overlay styling
│   │   └── assets/models/
│   │       └── White_Haired_Girl.vrm  # Personal model included in the private repository
│   ├── dashboard/                  # Dashboard control center
│   │   ├── dashboard.html          # Neumorphic widget dashboard
│   │   ├── dashboard.js            # Widget state, real-time telemetry, chat
│   │   ├── flow_editor.html        # Visual node-based workflow editor canvas
│   │   ├── flow_editor.js          # SVG canvas node/bezier edge editor
│   │   ├── style.css               # Dashboard layout & styles
│   │   └── clay.css                # Knice Clay neumorphic design tokens
│   └── vendor/                     # Vendored client libraries
│       ├── three.module.js         # Three.js 3D engine (r169+)
│       ├── three-vrm.module.js     # @pixiv/three-vrm humanoid avatar library (v3.3.4)
│       └── GLTFLoader.js           # glTF/VRM asset loader
├── tests/                          # Automated verification test suite
│   ├── test_core_integration.py    # Hardware telemetry, hotkeys, tray via Python FFI
│   ├── test_bridge.py              # Python-JS bridge RPC & event dispatch tests
│   ├── test_flow_engine.py         # Automation DAG execution scenario tests
│   ├── test_tts_fallback.py        # TTS synthesis, fallback, and audio format tests
│   ├── test_ui_contracts.py        # UI DOM, Clay tokens, and SVG flow editor checks
│   └── test_e2e_runner.py          # Master acceptance criteria runner (Tiers 1-4)
├── scripts/                        # Windows build and run scripts
│   ├── build_core.ps1              # PowerShell Rust core release builder
│   ├── build_core.bat              # Batch Rust core release builder
│   ├── run.ps1                     # PowerShell application launcher with dependency check
│   └── run.bat                     # Batch application launcher
├── requirements.txt                # Python runtime dependencies
└── README.md                       # Complete documentation & usage guide
```

---

## 3. Core Features & Capabilities

### 3.1. Low-Level Core System Engine (`/core`)
* **Global Hotkey Thread**: Operates on an isolated Win32 message loop thread using `RegisterHotKey`. The default toggle hotkey is `Ctrl+Alt+A`. It triggers instant visibility toggling of both the avatar overlay and the dashboard without blocking the application.
* **Windows Shell System Tray**: Implemented using native `Shell_NotifyIconW` with a hidden window that listens for `TaskbarCreated` messages (auto-recovering if Explorer restarts). The context menu provides options to show/hide the overlay, show/hide the dashboard, and cleanly exit the application.
* **Real-Time Hardware Telemetry**:
  - **CPU & RAM**: Polled via `sysinfo` and Win32 system APIs for active CPU percentage and RAM consumption.
  - **Multi-Tier GPU Telemetry**: Sub-millisecond polling via NVML (`nvml.dll`) on NVIDIA hardware, seamlessly falling back to Windows PDH (Performance Data Helper) GPU 3D engine counters and DXGI adapter memory queries on Intel/AMD GPUs.
* **Audio Capture & VAD**: WASAPI microphone stream capture using `cpal` into a lock-free SPSC ring buffer with 16 kHz decimation and adaptive energy-based Voice Activity Detection.
* **Dual-Binding Architecture**: Compiles to `astra_core.dll` exporting both PyO3 ABI3 Limited API symbols (loadable directly by Python as `astra_core.pyd`) and standard `extern "C"` functions for ctypes dynamic linking fallback.

### 3.2. Application Shell & Window Orchestration (`/app`)
* **Dual-Window Architecture (`window_manager.py`)**: Powered by `pywebview` utilizing the Microsoft Edge WebView2 (Chromium) engine:
  1. **Avatar Overlay Window**: Frameless, transparent background (`WS_EX_LAYERED`), always-on-top (`WS_EX_TOPMOST`), with support for click-through (`WS_EX_TRANSPARENT`).
  2. **Dashboard Window**: Frameless, movable, dark neumorphic window hosting widget cards and the workflow editor.
* **Central Message Bridge (`bridge.py`)**: Exposes bidirectional RPC methods to frontend JavaScript via `window.pywebview.api` and pushes background telemetry events (`astra-telemetry`) and hotkey signals (`astra-hotkey`) to all active browser frames.
* **Scenario Flow Engine (`flow_engine.py`)**: Asynchronous directed acyclic graph (DAG) executor that runs automation sequences (triggers, conditions, actions).

### 3.3. 3D VRM Avatar Presentation & Lipsync (`/ui/avatar`)
* **Humanoid Avatar Model**: Shipped with an open-source anime avatar matching the Astra aesthetic (ash-lilac hair, expressive features, VRM 1.0/0.0 standard).
* **Continuous Idle Animation**: Harmonic breathing sway simulating natural spine, neck, and shoulder movement.
* **Procedural Eye Blinking**: Randomized blink intervals (3–6 seconds) driving the `blink` morph target blend shape.
* **Mouse Gaze & Head Tracking**: Tracks cursor screen coordinates across the desktop, smoothly rotating head and neck bones toward user focus.
* **Real-Time Speech Lipsync**: Uses Web Audio API's `AnalyserNode` FFT frequency domain analysis to extract formant energy bands, dynamically actuating vowel blend shapes:
  - `aa`: Open vowel formant band (low-mid frequencies)
  - `ih`: High front vowel formant band (high frequencies)
  - `ou`: Rounded back vowel formant band (deep bass frequencies)

### 3.4. Dark Neumorphic Dashboard (`/ui/dashboard`)
* **Clay Neumorphic Aesthetic**: Faithful representation of knice.tech design tokens (`#121418` obsidian base, `#1a1d24` surface elevation, `#5cb8e8` cyan accent, smooth pill buttons, and soft shadows).
* **Widget Cards**:
  - **Task Lists**: "Продукты" and "Планы" with interactive checkbox toggles, task creation, and dynamic progress bars.
  - **Quick Notes**: Sticky paper cards for instant scratchpad notes.
  - **Calendar**: Interactive day cards and scheduled events timeline.
  - **Weather Display**: Current temperature (`+18°`), weather conditions, and forecast timeline.
  - **Hardware Gauges**: Real-time circular SVG gauges for CPU %, RAM %, and GPU % metrics polled live from the Rust core.
  - **Assistant Chat Dialog**: Direct messaging interface with Astra, supporting voice speech synthesis playback.

### 3.5. Visual Workflow Node Editor (`flow_editor.html`, `flow_editor.js`)
* **Visual Node Canvas**: Interactive SVG canvas supporting zoom, pan, and drag-and-drop node placement.
* **Node Types**:
  - **Triggers**: Global hotkey press (`Ctrl+Alt+A`), time interval / schedule, audio voice activity detection (VAD).
  - **Conditions**: Hardware threshold checks (e.g. `CPU > 80%`), time windows.
  - **Actions**: Text-to-speech announcement (`speak`), app launch, notification dispatch, system telemetry log.
* **Interactive Wire Routing**: Cubic bezier spline connection lines with add/delete connection controls, port snapping, and real-time execution testing via `flow_engine.py`.

### 3.6. 3-Tier Speech Synthesis Pipeline (`voice_studio.py`)
Automatic, zero-configuration speech synthesis with intelligent fallback:
1. **Tier 1 (Cloud)**: Voice Studio / Fish Audio REST API when an API key is configured.
2. **Tier 2 (Neural Local/Online)**: Microsoft `edge-tts` (`ru-RU-SvetlanaNeural`) streaming high-quality neural voice synthesis.
3. **Tier 3 (Offline Win32 Fallback)**: Local offline Windows SAPI voice (`Microsoft Irina Desktop - Russian` via `pyttsx3`) or algorithmic PCM audio generator, ensuring the assistant operates out-of-the-box even in air-gapped environments.

---

## 4. Prerequisites

* **Operating System**: Windows 10 (Build 19041+) or Windows 11 (64-bit x86_64).
* **Python**: Python 3.8 to 3.15 (64-bit).
* **Rust Toolchain**: `cargo` and `rustc` 1.70+ with the `x86_64-pc-windows-msvc` target (install via [rustup.rs](https://rustup.rs/)).
* **C++ Build Tools**: Visual Studio Build Tools (C++ CMake & MSVC v143 toolset) for compiling Rust native dependencies.
* **WebView2 Runtime**: Microsoft Edge WebView2 Evergreen Runtime (preinstalled on modern Windows 10/11 installations).

---

## 5. Installation & Quick Start

### 5.1. Clone and Install Dependencies
From PowerShell or Command Prompt in the project root:

```powershell
# Install required Python dependencies
pip install -r astra_assistant/requirements.txt
```

### 5.2. Build the Rust Core Engine
Compile `astra_core` into an optimized release library:

```powershell
# Using PowerShell
.\astra_assistant\scripts\build_core.ps1

# Or using Batch
astra_assistant\scripts\build_core.bat
```

This generates `astra_core.dll` and `astra_core.pyd` in `astra_assistant/core/target/release/`.

### 5.3. Launching the Assistant
Launch using the automated scripts (which automatically check Python, verify dependencies, and compile the core if missing):

```powershell
# Launch from root using PowerShell
.\run.ps1

# Or launch from root using Batch
.\run.bat
```

---

## 6. Command Line Interface & Launch Options

Both `run.ps1`, `run.bat`, and `python -m astra_assistant.app.main` accept the following command line flags:

| Flag | Description |
|---|---|
| `--check`, `--test` | Run pre-flight diagnostic self-checks on core FFI, window manager, flow engine, and bridge, then exit with code `0`. |
| `--debug` | Enable verbose debug logging and activate WebView2 developer inspector tools. |
| `--no-tray` | Skip Windows notification area system tray icon initialization. |
| `--no-hotkey` | Skip registering the global Windows hotkey hook. |

### Diagnostic Pre-flight Check Example:
```powershell
.\run.ps1 --check
```
Output:
```
====================================================================
ASTRA APPLICATION SHELL DIAGNOSTICS & SYSTEM CHECK
====================================================================
Platform:       win32 (3.15.2)
Webview engine: Available
Core FFI:       Available
Display res:    1920x1080
Flow engine:    3 pre-configured workflows loaded
Bridge metrics: CPU=8.2%, RAM=54.0%, GPU=3.0%
--------------------------------------------------------------------
DIAGNOSTICS: ALL SHELL MODULES READY (EXIT 0)
====================================================================
```

---

## 7. Keyboard Shortcuts & User Controls

* **`Ctrl + Alt + A`**: Global system hotkey. Toggles visibility of the 3D Avatar Overlay and the Dashboard from anywhere in Windows.
* **Avatar Dragging**: Click and drag anywhere on the avatar character to reposition the overlay on your screen.
* **Click-Through Mode**: Can be toggled from the Dashboard settings or bridge API to allow mouse clicks to pass through transparent regions of the avatar overlay to background windows.
* **System Tray Context Menu**:
  - Right-click the Astra icon in the Windows notification area:
    - *Toggle Overlay*: Shows or hides the 3D VRM character.
    - *Toggle Dashboard*: Shows or hides the control center.
    - *Quit Astra*: Cleanly shuts down background threads and exits.

---

## 8. Automated Test Suite

Astra includes a 5-tier acceptance and verification test suite located in `astra_assistant/tests/`.

### 8.1. Running the Test Suite

Run the master test runner:
```powershell
python astra_assistant/tests/test_e2e_runner.py
```

Or execute via standard Python `unittest`:
```powershell
python -m unittest discover -s astra_assistant/tests -p "test_*.py"
```

### 8.2. Test Suite Architecture

| Test Module | Coverage Area |
|---|---|
| `test_core_integration.py` | Win32 hotkey loop, tray registration, CPU/RAM/GPU telemetry polling, WASAPI audio capture & VAD. |
| `test_bridge.py` | JavaScript-Python RPC bridge, parameter marshaling, window attachment, push event broadcasting. |
| `test_flow_engine.py` | Automation DAG scenarios, trigger conditions, action execution, custom node pipelines. |
| `test_tts_fallback.py` | Voice Studio client, Edge-TTS fallback, offline Windows SAPI fallback, audio format compliance. |
| `test_ui_contracts.py` | DOM element validation, Clay CSS design tokens, Three.js VRM loader contracts, SVG node editor. |
| `test_e2e_runner.py` | Master E2E runner validating the complete set of acceptance criteria across Tiers 1–4. |

---

## 9. Configuration & Customization

Application settings are loaded from `astra_assistant/app/config.py` with user overrides stored in `~/.astra_assistant/config.json`.

```json
{
  "hotkey": "Ctrl+Alt+A",
  "avatar_window": {
    "width": 420,
    "height": 600,
    "always_on_top": true,
    "click_through": false
  },
  "dashboard_window": {
    "width": 1080,
    "height": 720
  },
  "tts": {
    "preferred_voice": "ru-RU-SvetlanaNeural",
    "fallback_enabled": true
  }
}
```

---

## 10. Technology Stack Summary

| Subsystem | Technologies & Libraries |
|---|---|
| **Core Systems** | Rust 2021, Windows Win32 API (`windows` crate), `sysinfo`, `cpal` (WASAPI), NVML, PDH |
| **FFI Bindings** | PyO3 0.20 (ABI3 Limited API targeting `python3.dll`), `ctypes` fallback, C-FFI |
| **Application Layer** | Python 3.8+, `pywebview` 6.2+, `edge-tts`, `pyttsx3`, `psutil`, `requests` |
| **Rendering & 3D** | Three.js (r169+), `@pixiv/three-vrm` (v3.3.4), Web Audio API FFT Analyser |
| **Frontend UI** | HTML5 Canvas, SVG visual graph editor, CSS Clay Neumorphism, Edge Chromium WebView2 |

---

## 11. License

Clean-room open-source implementation for personal assistant workflows. All bundled vendor assets and model references are used in accordance with their respective open licenses.
