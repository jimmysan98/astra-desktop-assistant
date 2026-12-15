# TEST_INFRA.md: Automated Test Infrastructure & Verification Architecture

## Project: Astra Desktop Personal Assistant
- **Target System**: Windows 10 / Windows 11 (x86_64)
- **Framework**: Python 3 standard library `unittest` + pytest-compatible test suites
- **Master Test Runner**: `astra_assistant/tests/test_e2e_runner.py`
- **Specification Source**: `ORIGINAL_REQUEST.md`, `PROJECT.md`

---

## 1. Executive Summary & Testing Philosophy

The Astra Desktop Assistant is a hybrid high-performance Windows desktop application comprising:
1. Low-level native Rust core (`astra_core`) with Win32, Shell, NVML/PDH, and WASAPI hooks.
2. Python orchestration shell (`pywebview`) hosting a dual-window interface (transparent VRM avatar overlay + dark minimalist dashboard).
3. Visual node-based workflow scenario runner (`flow_engine.py`).
4. 3-tier speech synthesis pipeline (`voice_studio.py` -> `edge-tts` -> Windows SAPI / mock stream).
5. Three.js / `@pixiv/three-vrm` real-time 3D animation, gaze tracking, and lipsync morphing.

### Testing Principles:
- **Opaque-Box & Interface-Driven**: Tests are designed strictly against the interface contracts defined in `PROJECT.md` and requirements from `ORIGINAL_REQUEST.md`.
- **Progressive Testability & Graceful Isolation**: Tests execute against live native binaries and real modules whenever available, but include built-in fallback harnesses/mocks to allow independent, hermetic verification in headless CI environments or before all native binaries are linked.
- **Strict Determinism**: Zero reliance on nondeterministic network states or timing races; all async and streaming components feature verifiable timeouts and deterministic bounds.

---

## 2. Four-Tier Testing Methodology

The Astra test suite employs a 4-Tier testing hierarchy ensuring multi-layered verification:

```
┌────────────────────────────────────────────────────────────────────────┐
│ Tier 4: Real-World Workload Testing                                    │
│ - End-to-end user journeys (Morning Briefing scenario, telemetry loop, │
│   speech streaming to avatar with viseme extraction, click-through)    │
├────────────────────────────────────────────────────────────────────────┤
│ Tier 3: Pairwise Combinatorial Testing                                 │
│ - Cross-feature matrix (TTS fallback tiers x audio formats;            │
│   Hotkey modifiers x tray state; Node types x error policies)          │
├────────────────────────────────────────────────────────────────────────┤
│ Tier 2: Boundary Value Analysis (BVA)                                  │
│ - Extreme & boundary inputs (CPU/RAM/GPU 0% / 100%, hotkey ID limits,  │
│   audio sample rates 44.1k/48k/16k, empty DAGs, base64 data URIs)      │
├────────────────────────────────────────────────────────────────────────┤
│ Tier 1: Category-Partition Testing                                     │
│ - Equivalence classes per function & contract (valid/invalid schemas,  │
│   RPC calls, event dispatches, blend shapes 'aa', 'ih', 'ou', 'blink') │
└────────────────────────────────────────────────────────────────────────┘
```

### 2.1 Tier 1: Category-Partition Testing
Divides each subsystem's inputs and outputs into mutually exclusive equivalence classes:
- **Rust Core Telemetry**: Valid float percentage range `[0.0, 100.0]`, RAM byte counters, GPU provider resolution (NVML, PDH, DXGI).
- **Global Hotkey Subsystem**: Key modifier bitmasks (`MOD_CONTROL | MOD_ALT | MOD_NOREPEAT`), VK code mapping (`0x41` for 'A'), hotkey registration success vs. error `1409` (already registered).
- **System Tray**: Menu action events (`toggle_overlay`, `toggle_dashboard`, `quit`), taskbar restart handling.
- **Python-JS Bridge**: JSON RPC serialization, dispatching `CustomEvent` (`astra-telemetry`, `astra-hotkey`), window visibility commands.
- **Flow Engine**: Node category partitions (`trigger`, `action`, `condition`), branch resolution (`true` vs. `false`), topological DAG ordering.
- **TTS Pipeline**: Voice Studio API client, local neural `edge-tts`, Windows SAPI `pyttsx3`, Base64 Data URI formatting.
- **UI Contracts**: Neumorphic dashboard widget schemas, flow editor node/edge representations, VRM blend shapes (`aa`, `ih`, `ou`, `blink`).

### 2.2 Tier 2: Boundary Value Analysis (BVA)
Tests limits, off-by-one errors, and boundary transitions:
- Telemetry: Metrics at exactly `0.0%`, `50.0%`, `99.9%`, `100.0%`, and out-of-bound handling (`< 0`, `> 100`).
- Audio & VAD: Sample rates at `16,000 Hz`, `44,100 Hz`, `48,000 Hz`; VAD threshold bounds (`dB` levels from `-90 dB` silence to `0 dB` full scale).
- Flow DAGs: Empty flow graph (0 nodes), single-node graph, deep chain (50 nodes), cyclic graph rejection.
- Data Payloads: Empty string text synthesis, very long strings (10,000 characters), Base64 chunking and padding boundaries.

### 2.3 Tier 3: Pairwise Combinatorial Testing
Examines interaction effects across configuration matrices:
- **Matrix 1: TTS Engine & Audio Encoding**:
  - Factors: Engine (Voice Studio, Edge-TTS, SAPI, Synthetic Mock) x Audio Format (MP3, WAV, PCM) x Text Encoding (ASCII, Cyrillic UTF-8, Punctuation/Emoji).
- **Matrix 2: Hotkey Modifiers & Application States**:
  - Factors: Modifiers (`Ctrl+Alt`, `Alt+Shift`, `Ctrl+Win`) x Target Action (`toggle_overlay`, `toggle_dashboard`, `run_flow`) x Window State (Minimized, Hidden, On-Top, Click-Through).
- **Matrix 3: Flow Engine Execution Paths**:
  - Factors: Node Types (`hotkey`, `telemetry`, `open_url`, `speak_tts`, `delay`) x Condition Results (`True`, `False`) x Error Policies (`stop`, `continue`).

### 2.4 Tier 4: Real-World Workload Testing
Validates end-to-end integration and user scenarios:
- **Workload 1: "Morning Briefing" Scenario**:
  - Triggered by shortcut `Ctrl+Alt+A` -> hardware telemetry sampled -> voice synthesis generates audio greeting -> avatar visemes extracted (`aa`, `ih`, `ou`) -> dashboard task progress updated.
- **Workload 2: Telemetry Under Load**:
  - Sustained 10 Hz polling loop verifying zero memory leakage, non-blocking UI bridge responsiveness, and gauge data stability.
- **Workload 3: Desktop Companion Interaction**:
  - Avatar overlay click-through toggle (`WS_EX_TRANSPARENT`), gaze coordinates tracking, and simulated window minimize/restore cycles.

---

## 3. Test Suite Architecture & File Layout

All tests reside under `astra_assistant/tests/` and are directly executable via Python's standard `unittest` or `pytest`:

```
astra_assistant/
└── tests/
    ├── __init__.py
    ├── test_core_integration.py    # Hardware telemetry, hotkeys, tray, WASAPI audio & VAD
    ├── test_bridge.py              # Python-JS bidirectional bridge, RPC serialization, push events
    ├── test_flow_engine.py         # Automation scenario DAG, triggers, conditions, actions, error policies
    ├── test_tts_fallback.py        # Voice Studio, Edge-TTS, SAPI/Mock fallback, Base64 streaming, visemes
    ├── test_ui_contracts.py        # Dashboard widgets, flow editor node/edge schema, Three.js VRM blend shapes
    └── test_e2e_runner.py          # Master test runner with Tier 1-4 reporting and exit code 0 enforcement
```

---

## 4. Test Specifications & Target Contracts

### 4.1 `test_core_integration.py`
- **Telemetry Verification**:
  - Polls `get_hardware_metrics()` -> validates presence and numeric ranges of `cpu_percent`, `ram_percent`, `gpu_percent`.
  - Validates memory byte values: `ram_used_bytes <= ram_total_bytes`.
- **Hotkey Management**:
  - Tests `register_hotkey(modifiers, vk_code)` (Ctrl+Alt+A: modifiers=`0x0003`, vk=`0x41`).
  - Tests `unregister_hotkey(hotkey_id)` and event polling queue `poll_hotkey_events()`.
- **System Tray Subsystem**:
  - Tests tray initialization `setup_tray(title, icon_path)`.
  - Tests tray event dispatching: `toggle_overlay`, `toggle_dashboard`, `quit`.
- **Audio Capture & VAD**:
  - Tests audio pipeline start/stop lifecycle.
  - Validates RMS / dB energy calculation, VAD `is_voice_active()` boolean state, and volume level `[0.0, 1.0]`.

### 4.2 `test_bridge.py`
- **Python-JS Bridge Contracts**:
  - Validates `pywebview.api` exposure: `get_system_metrics()`, `toggle_click_through()`, `speak_text()`, `execute_flow()`, `toggle_window()`.
  - JSON serialization: Verifies valid JSON responses with strict type compliance.
- **Push Event Delivery**:
  - Verifies formatted `CustomEvent` generation: `astra-telemetry`, `astra-hotkey`.
  - Ensures bidirectional thread safety without blocking the UI main loop.

### 4.3 `test_flow_engine.py`
- **DAG Execution & Validation**:
  - Validates scenario graph parsing (nodes, edges, port handles `top`, `bottom`, `true`, `false`).
  - Tests topological sort and acyclic structure validation.
- **Node Execution**:
  - Triggers: Hotkey, telemetry threshold, time/interval.
  - Conditions: Process running, variable equality, threshold comparisons.
  - Actions: Open URL, launch app, type text, notification, speak TTS, delay.
- **Branching & Error Policies**:
  - Verifies execution follows `true` port when condition passes and `false` port when condition fails.
  - Verifies `"error_policy": "continue"` logs and proceeds; `"error_policy": "stop"` halts graph.

### 4.4 `test_tts_fallback.py`
- **3-Tier Fallback Hierarchy**:
  - Tier 1: Voice Studio / Fish Audio API (verified with mock or real endpoint).
  - Tier 2: Neural `edge-tts` (Russian voice `ru-RU-SvetlanaNeural`).
  - Tier 3: Offline Windows SAPI (`pyttsx3`) and deterministic PCM audio generator.
- **Audio Stream Format & Visemes**:
  - Verifies Base64 Data URI output: `data:audio/mp3;base64,...` or `data:audio/wav;base64,...`.
  - Verifies decoded audio header validity (MP3 ID3 / sync word or RIFF WAV header).
  - Verifies amplitude & viseme data extraction: blend shapes `aa`, `ih`, `ou` with normalized weights `0.0` to `1.0`.

### 4.5 `test_ui_contracts.py`
- **Dashboard Widget Schema Validation**:
  - Task List: Tasks schema ("Продукты", "Планы"), checked/unchecked status, progress calculation.
  - Quick Notes: Content string, title, timestamp.
  - Calendar: Timeline items with `time` and `title`.
  - Weather: City, temperature format (e.g., `+18°`), forecast pills.
  - Telemetry Gauges: CPU/RAM/GPU widget state bindings.
  - Chat: Message role (`user`, `assistant`), timestamp, text.
- **Flow Editor Contracts**:
  - Validates SVG canvas node representation (position `{x, y}`, port definitions).
  - Validates bezier edge connector data structure (`from`, `to`, `fromPort`, `toPort`).
- **Three.js VRM Avatar Blend Shapes**:
  - Validates presence of morph target names: `aa`, `ih`, `ou`, `blink`.
  - Validates blend shape value clamping `[0.0, 1.0]`.

### 4.6 `test_e2e_runner.py`
- **Master Test Orchestrator**:
  - Dynamically discovers and runs all test suites (`test_core_integration`, `test_bridge`, `test_flow_engine`, `test_tts_fallback`, `test_ui_contracts`).
  - Organizes test execution by Tier 1 (Category-Partition), Tier 2 (Boundary Values), Tier 3 (Pairwise Combinations), Tier 4 (Workloads).
  - Prints clear summary with total test counts, tier pass rates, and execution durations.
  - Exits with returncode `0` on 100% pass, or nonzero on failure.

---

## 5. Requirements Traceability Matrix

| Requirement | Description | Verifying Test Suite | Tiers Covered |
|---|---|---|---|
| **R1** | Low-Level Core System Engine | `test_core_integration.py` | Tier 1, 2, 4 |
| **R2** | App Shell & Flow Engine | `test_bridge.py`, `test_flow_engine.py` | Tier 1, 2, 3, 4 |
| **R3** | 3D VRM Avatar Presentation & Lipsync | `test_ui_contracts.py`, `test_tts_fallback.py` | Tier 1, 2, 4 |
| **R4** | Dashboard & Visual Flow Editor UI | `test_ui_contracts.py`, `test_flow_engine.py` | Tier 1, 2, 3 |
| **R5** | Speech Synthesis (TTS) & Audio Pipeline | `test_tts_fallback.py` | Tier 1, 2, 3, 4 |
| **R6** | Build & Launch Automation | `test_e2e_runner.py` | Tier 4 |

---

## 6. Execution Instructions

### Running Individual Test Suites:
```powershell
# From the project root (d:\deepseek-harness\default-workspace):
python -m unittest astra_assistant/tests/test_core_integration.py
python -m unittest astra_assistant/tests/test_bridge.py
python -m unittest astra_assistant/tests/test_flow_engine.py
python -m unittest astra_assistant/tests/test_tts_fallback.py
python -m unittest astra_assistant/tests/test_ui_contracts.py
```

### Running Complete E2E Suite via Master Runner:
```powershell
python astra_assistant/tests/test_e2e_runner.py
```
Expected output:
```
======================================================================
ASTRA DESKTOP ASSISTANT — E2E AUTOMATED TEST SUITE RUNNER
======================================================================
[TIER 1] Category-Partition Verification       : PASSED (XX/XX)
[TIER 2] Boundary Value Analysis (BVA)         : PASSED (XX/XX)
[TIER 3] Pairwise Combinatorial Verification   : PASSED (XX/XX)
[TIER 4] Real-World Workload Scenarios         : PASSED (XX/XX)
----------------------------------------------------------------------
TOTAL TESTS: XX | PASSED: XX | FAILED: 0 | SKIPPED: 0
DURATION: X.XXs
OVERALL STATUS: 100% SUCCESS
======================================================================
```
Exit code: `0`
