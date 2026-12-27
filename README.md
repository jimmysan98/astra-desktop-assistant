<div align="center">

**English** | [Русский](README.ru.md)

<br/>

<img src="ui/assets/logo.svg" alt="Astra Desktop Assistant" width="84" height="84" />

# Astra Desktop Assistant

**A Windows AI desktop companion with a live 2.5D / 3D VRM avatar, hands-free voice PC control, local vision (OCR + NanoDet), offline Russian speech, and a native Rust system core.**

[![Latest Release](https://img.shields.io/github/v/release/jimmysan98/astra-desktop-assistant?style=for-the-badge&color=5cb8e8&label=Release)](https://github.com/jimmysan98/astra-desktop-assistant/releases/latest)
[![Platform](https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-0078D6?style=for-the-badge&logo=windows&logoColor=white)](#windows-installation)
[![Rust Core](https://img.shields.io/badge/Core-Rust%20%2B%20Python%203.13-dea584?style=for-the-badge&logo=rust&logoColor=white)](#architecture)
[![Offline Speech](https://img.shields.io/badge/Speech-Silero%20%2B%20Vosk%20Offline-7c5cff?style=for-the-badge)](#voice--microphone)
[![License: MIT](https://img.shields.io/badge/License-MIT-3fb950?style=for-the-badge)](#license)

<br/>

**[⬇️ Download AstraSetup.exe (Windows x64)](https://github.com/jimmysan98/astra-desktop-assistant/releases/latest)** · **[✨ What's New in v1.7.0](#whats-new-in-v170)** · **[🖼️ Screenshots](#screenshots)** · **[🚀 Quick Start](#quick-start)** · **[🇷🇺 Русская документация](README.ru.md)**

<br/>

<img src="docs/screenshots/dashboard-home.png" alt="Astra Desktop Assistant — Home Dashboard" width="100%" />

</div>

> [!NOTE]
> The app UI and built-in voice commands are currently primarily in Russian. This English README documents the full application and v1.7.0 capabilities; see [README.ru.md](README.ru.md) for the full Russian guide.

---

## Highlights

- **Live Desktop Character Overlay** — interactive 2.5D **Kujira** (walking, taskbar & window seating, poses, gestures) and 3D VRM **White_Haired_Girl** with real-time Web Audio FFT lip-sync, gaze tracking, and custom `.vrm` / portrait import.
- **Hands-Free Voice & Natural PC Control** — launch apps, open websites & YouTube, control windows, edit Notepad with readback verification, draft/send chat messages, and run multi-step AI desktop tasks without manually selecting a window.
- **Local-First Speech & Vision** — offline Russian ASR (**Vosk** + **Silero VAD**), offline neural TTS (**Silero TTS v5.6**), and local screen analysis (**Windows OCR** + **NanoDet**). Optional cloud API keys (DeepSeek, Fish Audio, ElevenLabs, Brave Search) are encrypted locally with **Windows DPAPI**.
- **Native Rust Core (`astra_core`)** — low-latency **WASAPI** audio capture, global hotkeys (`Ctrl+Alt+A`, `Alt+Z`), native Windows tray integration, and real-time **CPU / RAM / GPU** hardware telemetry.

---

## What's New in v1.7.0

- **Universal Windows App Discovery (`pc_app_discovery.py`)** — safe, pure-Python `.lnk` shortcut & `App Paths` registry discovery (zero PowerShell/cmd spawning) with Russian and English aliases (`VS Code`, `Word`, `Excel`, `Telegram`, `Discord`, `Steam`, `Chrome`, `Edge`, `OBS`, `Spotify`, `Obsidian`, `Photoshop`, etc.) and strict chat idiom filtering.
- **Hands-Free Natural Voice Routing** — speak natural commands directly with the microphone enabled without mandatory wake-word prefixing (toggleable via **«Только по имени»** in the command bar). Supports browser/YouTube search, Discord servers/channels, Steam game launch, Calculator expressions, mode switching, and active window actions.
- **Verified Voice Notepad Editing (`pc_notepad.py`)** — supports *«Добавь в Блокноте вторую строку»* (insert second line), *«Добавь новую строку»* (append line), and full text replacement with atomic Win11 RichEdit insertion, post-edit document readback verification, and resilience to asynchronous window title updates.
- **Upgraded Rust Audio Engine (`astra_core`)** — preserves up to **320 ms** pre-roll audio before speech onset (**256 ms** on barge-in) so leading syllables are never clipped, improves AGC and echo-suppression reset, and adds native `set_wake_only` support.
- **Hardened Voice Confirmation Safety** — binds spoken approvals («да» / «отмена») to the exact active prompt ID, rejects interrogative «да?» as consent, and automatically dismisses the UI review card once approved or cancelled by voice (`pc.review.done`).

---

## Screenshots

<table>
  <tr>
    <td width="38%" align="center" valign="top">
      <img src="docs/screenshots/avatar-kujira-bar.png" alt="Kujira 2.5D Avatar and Floating Command Bar" width="100%" />
      <br/><sub><b>Floating Kujira 2.5D Avatar</b> — compact command bar and live speech captions right over your desktop</sub>
    </td>
    <td width="62%" align="center" valign="top">
      <img src="docs/screenshots/command-bar-modes.png" alt="Command Bar Execution Modes" width="100%" />
      <br/><sub><b>Floating Command Bar</b> — instant switching between Direct, Background, and Reviewed modes, wake-word toggle, and AI access controls</sub>
      <br/><br/>
      <img src="docs/screenshots/dashboard-desktop.png" alt="Desktop Widgets Dashboard" width="100%" />
      <br/><sub><b>Desktop Widgets</b> — live Rust Core CPU/RAM/GPU telemetry, weather, tasks, calendar, Obsidian (.md) notes, and media controls</sub>
    </td>
  </tr>
  <tr>
    <td colspan="2">
      <table>
        <tr>
          <td width="33%" align="center" valign="top">
            <img src="docs/screenshots/dashboard-character.png" alt="Character Studio" width="100%" />
            <br/><sub><b>Character Studio</b> — Kujira 2.5D &amp; 3D VRM selector, emotions, taskbar poses, and scale</sub>
          </td>
          <td width="33%" align="center" valign="top">
            <img src="docs/screenshots/dashboard-commands.png" alt="Voice Commands Editor" width="100%" />
            <br/><sub><b>Voice Commands</b> — custom voice triggers for apps, websites, Steam games, and announcements</sub>
          </td>
          <td width="33%" align="center" valign="top">
            <img src="docs/screenshots/dashboard-voice.png" alt="Voice Studio and WASAPI Microphone" width="100%" />
            <br/><sub><b>Voice &amp; Microphone Studio</b> — offline Silero v5.6 voices, Fish Audio, ElevenLabs, and WASAPI device meter</sub>
          </td>
        </tr>
      </table>
    </td>
  </tr>
</table>

---

## Windows Installation

### Option 1 — Ready-Made Installer (Recommended)

1. Download **`AstraSetup.exe`** from **[Releases](https://github.com/jimmysan98/astra-desktop-assistant/releases/latest)**.
2. Run `AstraSetup.exe` and follow the setup wizard.
   - Python and Rust are **not required** — the standalone package bundles the app, prebuilt native `astra_core`, `White_Haired_Girl.vrm`, 2.5D `Kujira`, local `NanoDet` vision, voice packs, `Silero TTS v5.6`, `Silero VAD`, and `Vosk`.
3. Launch **Astra Assistant** from the Desktop or Start Menu. Uninstall anytime via standard Windows Apps & Features.

### Option 2 — Install from Source

```powershell
git clone https://github.com/jimmysan98/astra-desktop-assistant.git
cd astra-desktop-assistant
.\install.bat
```

Or click **Code → Download ZIP**, extract (for example to `C:\Astra`), and double-click **`install.bat`**. It automatically installs Python 3.13 x64, Visual C++ Redistributable, and WebView2 Runtime if missing, creates `.venv`, installs [requirements-streaming.txt](requirements-streaming.txt), downloads SHA-256 verified speech models (Silero TTS v5.6 + Vosk small ru 0.22), creates shortcuts, and runs a self-check.

- Launch: Desktop shortcut or [run.bat](run.bat)
- Fully offline mode: [AstraOffline.bat](AstraOffline.bat)
- Uninstall: [uninstall.bat](uninstall.bat) (`uninstall.bat /all` also removes local settings and chat history)

> [!TIP]
> **Requirements:** Windows 10/11 x64, ~4 GB free disk space. Re-running `install.bat` is safe and updates dependencies after `git pull`.

---

## Quick Start

Type a command into the compact bar above the avatar (**«Что сделать в приложении?»**) or enable the microphone and speak naturally — no manual window picking required:

- `Открой Блокнот и напечатай «План на сегодня»` — open Notepad and type text
- `Добавь в Блокноте вторую строку` — verified voice line insertion in Notepad
- `Открой YouTube и найди видео про Python` — open YouTube and search
- `Открой Discord и перейди на сервер Работа в канал общий` — navigate Discord server & channel
- `Открой Steam и запусти Dota 2` — launch an installed Steam game
- `В калькуляторе вычисли 17 умножить на 23` — calculate 17 × 23 via Calculator

Ordinary questions in chat or on the bar answer with text and voice without launching apps. Ambiguous targets ask for clarification, and sensitive actions require confirmation.

### Controls & Hotkeys

| Control | Action |
|---|---|
| **`Ctrl + Alt + A`** | Open the floating command bar (or stop an active task) |
| **`Alt + Z`** *(fallback `Alt + Shift + Z`)* | Show or hide the avatar and command bar |
| **`Esc`**, stop button, mouse movement, or **«Стоп»** | Instantly stop execution and release held keys |
| **Close (`×`) / Star button** | Collapse bar to a star above the avatar; click star to restore |
| **«Сразу» → «Чат»** or double-click avatar | Open the full Dashboard, chat history, widgets, and settings |

### Desktop Execution Modes

| Mode | Behavior |
|---|---|
| **Direct (`Сразу`)** *(default)* | Targets the last active app or the explicitly named window. Moving the mouse, pressing a key, or pressing `Esc` immediately stops system input. |
| **Background (`В фоне`)** | Interacts via Windows UI Automation without moving your system cursor or touching the clipboard, so you can keep working in another window. |
| **Reviewed (`С проверкой`)** | Opens a window picker and action preview before execution, including step-by-step confirmation (**«По шагам»**). |

---

## Screen Vision & Voice

### Screen & Image Understanding

- **One-shot inspection:** ask *«Астра, что видишь на экране?»* or *«Что за ошибка на экране?»* (choose display in the `+` menu for multi-monitor setups).
- **10-minute screen mode:** `+ → Режим экрана на 10 минут` captures a fresh frame on each question without background recording. Stop anytime via **«Выключить»** or *«Астра, выключи режим экрана»*.
- **Files & images:** drag-and-drop images, PDF, DOCX, CSV, or code files into chat, or paste screenshots with `Ctrl+V`.

By default, screen inspection runs **locally** using Windows OCR and [NanoDet](resources/vision/README.md) (80 object classes). For rich visual understanding, configure an image-capable model (such as [DeepSeek Flash](https://api-docs.deepseek.com/guides/vision/)) and explicitly opt in to screen image sharing in the `+` menu. See [SOURCE_SETUP.md](SOURCE_SETUP.md#файлы-и-снимки-в-чате).

### Voice & Microphone

- **WASAPI Input:** open **Settings → Voice interaction («Голосовое общение»)**, refresh devices, select your microphone, and save. Local **Vosk** decodes speech incrementally and executes commands right after end-of-phrase silence.
- **3-Tier Speech Synthesis:**
  1. **Offline Local:** **Silero TTS v5.6** (5 Russian voices) + bundled prompt bank and voice packs.
  2. **Optional Cloud Studios:** **Fish Audio** and **ElevenLabs** (using your own API key).
  3. **Fallback:** Microsoft `edge-tts` and Windows SAPI.

See [docs/OFFLINE.md](docs/OFFLINE.md) for offline voice details.

---

## Architecture

```mermaid
flowchart TB
    subgraph UI["Frontend (WebView2 / Edge Chromium)"]
        A["2.5D Kujira / 3D VRM Overlay<br/>Three.js · @pixiv/three-vrm · Web Audio Lipsync"]
        B["Floating Command Bar (bar.html)<br/>Hands-free · Direct / Background / Reviewed"]
        C["Neumorphic Dashboard (dashboard.html)<br/>Chat · Widgets · Commands · Workshop · Studios"]
    end

    subgraph PY["Orchestration Layer (Python 3.13 + pywebview)"]
        D["Bridge & Runtime<br/>WebSocket RPC · Windows DPAPI · Profiles"]
        E["PC Control & App Discovery<br/>UI Automation · Win32 Input · Notepad Readback"]
        F["Speech & Vision Pipeline<br/>Vosk · Silero VAD/TTS · Windows OCR · NanoDet"]
    end

    subgraph RUST["Native Core (Rust · astra_core.pyd)"]
        G["WASAPI Audio Engine<br/>320ms Pre-roll · AGC · Wake-only"]
        H["Win32 System Services<br/>Global Hotkeys · Tray · CPU/RAM/GPU Telemetry"]
    end

    UI <--> D
    D <--> E
    D <--> F
    E <--> H
    F <--> G
    D <--> H
```

<details>
<summary><b>🛠️ Developer Guide: Building, Testing & Privacy</b></summary>

<br/>

### Build from Source

```powershell
# Rebuild native Rust core and sync prebuilt core\astra_core.pyd
.\scripts\build_streaming.ps1 -PythonExe .\.venv\Scripts\python.exe -SyncPrebuilt

# Build standalone Windows installer (dist\installer\AstraSetup.exe, requires Inno Setup 6)
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1

# Run environment diagnostics and verification tests
.\.venv\Scripts\python.exe -X utf8 run_astra.py --check
.\.venv\Scripts\python.exe -m pytest tests\test_universal_app_discovery.py tests\test_notepad_verified.py tests\test_pc_live.py -q
node --test tests\test_notepad_voice_ui.mjs tests\test_voice_review_ui.mjs
```

### Privacy & Local Storage

Cloud provider keys (DeepSeek, Fish Audio, ElevenLabs, Brave Search) are never committed to the repository. Each user enters their own keys in app settings, encrypted locally via **Windows DPAPI**. Settings, chats, and memory live under `%USERPROFILE%\.astra_assistant`.

### Additional Docs

- [README.ru.md](README.ru.md) — full Russian documentation & command tables
- [SOURCE_SETUP.md](SOURCE_SETUP.md) — detailed source configuration, commands, and screen/file limits
- [docs/OFFLINE.md](docs/OFFLINE.md) — offline speech and voice packs
- [TEST_INFRA.md](TEST_INFRA.md) & [TEST_READY.md](TEST_READY.md) — verification plans
- [Avatar credits](ui/avatar/assets/characters/CREDITS.md) — bundled character attribution

</details>

---

## License

The original Astra project code and documentation that the project copyright holder can license are available under the [MIT License](LICENSE).

Third-party libraries, models, artwork, avatars, voices, and other bundled assets are **not** relicensed by this file; their own licenses and permissions govern their use. The Kujira character resources are identified as **CC BY-NC-SA 4.0** in the [avatar credits](ui/avatar/assets/characters/CREDITS.md). The MIT license does not grant distribution or commercial-use rights for `White_Haired_Girl.vrm` or other third-party characters. Review the respective terms and obtain any required permissions before redistributing assets or the packaged application.

## Feedback

Please report reproducible issues and suggestions via [GitHub Issues](https://github.com/jimmysan98/astra-desktop-assistant/issues) (include Windows version, Astra version, steps to reproduce, and non-sensitive logs). If you find Astra useful, consider giving the project a star!
