**English** | [Русский / original documentation](README.ru.md)

# Astra Desktop Assistant

A Windows AI desktop companion with an animated VRM avatar, voice commands, a configurable AI backend, and desktop automation. Built with Python, a native Rust core, Three.js and WebView2.

**[Download the latest Windows installer](https://github.com/jimmysan98/astra-desktop-assistant/releases/latest)**

The interface and voice examples are currently primarily Russian. This English guide describes the existing app; it does not change its language settings.

## Features

- Animated 3D VRM overlay and 2.5D character support, idle motion, gaze tracking and speech lip-sync.
- Natural-language commands for opening Windows applications, working with windows, typing text, and controlling the mouse or keyboard.
- Hands-free voice input, local Russian speech recognition (Vosk), Silero VAD and local Silero TTS, with optional cloud voice providers.
- Screen and window inspection using Windows OCR, local NanoDet object recognition and optional image-capable AI models.
- Configurable AI backends, chat, local history and memory, a dashboard and visual workflows.
- Direct, background and reviewed execution modes, with stop controls and confirmation for potentially dangerous actions.

Full assistant functionality depends on the selected provider, local resources and permissions. See [offline guide](docs/OFFLINE.md) and [source setup](SOURCE_SETUP.md) for detailed configuration.

## Windows installation

### Option 1: Ready-made installer (recommended)

1. Download **`AstraSetup.exe`** from [Releases](https://github.com/jimmysan98/astra-desktop-assistant/releases/latest).
2. Run the installer and follow the setup wizard. The standalone package includes the application, prebuilt native core, avatars, local vision resources and speech components; you do not need to install Python or Rust separately. An Internet connection may be required during setup.
3. Launch Astra Assistant from the desktop or Start menu. Uninstall through the standard Windows application settings.

### Option 2: Install from source

Download the ZIP or clone the repository:

```powershell
git clone https://github.com/jimmysan98/astra-desktop-assistant.git
cd astra-desktop-assistant
```

Run `install.bat`. It installs Python 3.13 x64, Visual C++ Redistributable and WebView2 where needed; creates `.venv`; installs [streaming dependencies](requirements-streaming.txt); downloads the required speech models with the documented verification step; creates shortcuts; and checks setup. The first setup may take 5–15 minutes and download about 2 GB.

Launch via the shortcut or [run.bat](run.bat). Use [AstraOffline.bat](AstraOffline.bat) for the source installation's offline profile. The standalone installer has its own offline shortcut. Local speech and commands are distinct from general AI chat, which depends on available local models or the selected provider.

## Quick start

Type a command into the field above the avatar («Что сделать в приложении?»). Examples for the existing Russian command interface:

- `Открой Блокнот и напечатай «План на сегодня»` — open Notepad and type “Plan for today.”
- `Открой YouTube и найди видео про Python` — open YouTube and look for Python videos.
- `Открой Steam и запусти Dota 2` — open Steam and run Dota 2.
- `В калькуляторе вычисли 17 умножить на 23` — calculate 17 × 23.

For voice commands, enable the microphone on the panel. You can use hands-free operation or choose the name-only mode («Только по имени»). Normal questions receive text or voice replies, without automatically opening applications. Astra asks for clarification when the target is ambiguous and for confirmation before potentially dangerous actions.

## Controls

| Control | Action |
|---|---|
| `Ctrl+Alt+A` | Open the command panel; stop an active task |
| `Alt+Z` | Hide/show the character and panel (fallback: `Alt+Shift+Z`) |
| Close panel | Collapse it to the star above the character; click the star to restore |
| «Сразу» → «Чат» | Full chat history, attachments and settings |
| Esc, stop button, mouse movement or «Стоп» | Stop execution and release held keys |

The microphone can be switched on/off separately.

## Screen and image understanding

- For one-time screen inspection, ask «Астра, что видишь на экране?» (“Astra, what do you see on the screen?”). Select the monitor from the + menu when using multiple displays.
- For repeated questions, enable the 10-minute screen mode from + («Режим экрана на 10 минут»). A fresh screenshot is captured for each question, rather than continuously recording between questions. You can stop it at any time.
- Add images manually through + → «Фото и файлы», drag-and-drop or Ctrl+V. Preview monitor screenshots through + → «Снимок экрана».
- Screen parsing is local by default. Windows OCR extracts text; [NanoDet](resources/vision/README.md) detects 80 object categories. For detailed image analysis, use a model that supports images, such as [DeepSeek Flash](https://api-docs.deepseek.com/guides/vision/), and enable screenshot sharing when necessary.

Manually attached files in cloud chat are processed for the selected model independently of the screen-sharing toggle. Text-only models may receive recognized text and a local description instead of the image. Screen inspection alone does not grant permission to control the keyboard or mouse. Close confidential content before sharing a screen. See [details and limitations](SOURCE_SETUP.md#файлы-и-снимки-в-чате).

## Desktop automation

- **Direct («Сразу»):** default mode. Works in the last active application or an explicitly named target. If there are several matching windows, switch to the intended one. Moving the mouse or pressing a key interrupts system input.
- **Background («В фоне»):** interacts with a named window through Windows interfaces without moving the system cursor or using the system clipboard for input. Keep part of the target window visible; do not minimize it. A turquoise pointer or keyboard indicator shows the current target. Switching to the selected window stops the task.
- **Reviewed («С проверкой»):** choose the window and review the action, action series or permitted transitions before running. Step-by-step mode («По шагам») supports up to five actions in one window with review at each step.

For tasks using an AI model, choose the provider and model in settings and configure your own key when required. Before sending data, review which windows and content are approved. The documented task limit is eight windows, 50 steps or ten minutes. Newly opened windows are not automatically approved. Before acting, the assistant rechecks the window; use review mode for important tasks. Cloud models can make mistakes.

Background input supports common buttons, scrolling, text fields, navigation and selection in standard editors. Password fields, right-click, clipboard shortcuts and application shortcuts such as Ctrl+F are not supported in background mode. If background input fails, it stops; switch to Direct mode if appropriate.

| Action | Example Russian command |
|---|---|
| Switch application | «Переключись на Блокнот» |
| Click | «Кликни здесь» |
| Type | «В окне Блокнот напечатай Привет» |
| Scroll | «Прокрути вниз» |
| Press key | «Астра, нажми клавишу Ввод» |
| Inspect a window without controlling it | «Что видишь в окне Блокнот?» |
| Read selected text | «Астра, посмотри, что я выделил» |
| Find visible text via OCR | «Покажи, где кнопка Поиск» |

Coordinates refer to pixels measured from the upper-left of the visible window area. Quote literal text to prevent command-like words from being interpreted as actions. The documented local action sequence supports 2–12 commands; review the steps before sending them.

## Messages in an open chat

Use + → «Мессенджер» with the intended chat open and its input field visible. Select draft, replace, clear, send, edit or delete your own message, then review the command and the recipient. The app supports accessible messaging controls and a single line of up to 1,000 characters. Send operations require confirmation; ambiguous edits stop. Astra does not select “delete for everyone.” Appearance in a chat does not guarantee delivery.

## Microphone and voice

Under Settings → Voice interaction («Голосовое общение»), refresh the devices, select a microphone and save the profile. After reconnecting hardware, refresh again. Vosk can recognize speech locally while you are talking, then executes the command at the end of the phrase. Adjust the end-of-phrase pause if needed. “Стоп” cancels unfinished voice-driven actions too.

## Build and development

Windows 10/11 x64; allow approximately 4 GB of free disk space and Internet access during installation. To build the installer from source:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1
```

Use [scripts/build_core.ps1](scripts/build_core.ps1) to rebuild the Rust core when needed. The standard setup includes a prebuilt `core/astra_core.pyd`.

- [SOURCE_SETUP.md](SOURCE_SETUP.md) — detailed source configuration, commands and features.
- [docs/OFFLINE.md](docs/OFFLINE.md) — voice and offline modes.
- [README.ru.md](README.ru.md) — original Russian guide and detailed English architecture, directory tree, test suite and technical reference.
- [TEST_INFRA.md](TEST_INFRA.md) and [TEST_READY.md](TEST_READY.md) — existing test plans.
- [Avatar credits](ui/avatar/assets/characters/CREDITS.md) — bundled character credits.

### Architecture overview

| Component | Technology |
|---|---|
| Native core (`core/`) | Rust, Win32, PyO3, WASAPI, telemetry and hotkeys |
| Application (`app/`) | Python, pywebview, window orchestration, RPC, voice and workflow engine |
| Avatar (`ui/avatar/`) | Three.js, VRM, Web Audio lip-sync |
| Dashboard (`ui/dashboard/`) | HTML, CSS, JavaScript, workflow editor |
| Packaging (`scripts/`) | Windows build scripts and Inno Setup |
| Verification (`tests/`) | Python and native tests |

## Privacy and troubleshooting

Cloud provider keys (including DeepSeek, Fish Audio, ElevenLabs and Brave Search) are configured by each user. The app documents use of Windows DPAPI for local credential storage. Settings, chats and memory are stored under `%USERPROFILE%\.astra_assistant`, not in this repository. Do not enter your keys into GitHub Issues or logs.

`uninstall.bat` removes source-install dependencies, models and shortcuts; `uninstall.bat /all` also removes local settings and chat history. Avoid the latter unless you intend to delete those records.

## License

The original Astra project code and documentation that the project copyright holder can license are available under the [MIT License](LICENSE).

Third-party libraries, models, artwork, avatars, voices, and other bundled assets are **not** relicensed by this file; their own licenses and permissions govern their use. The Kujira character resources are identified as CC BY-NC-SA 4.0 in the [avatar credits](ui/avatar/assets/characters/CREDITS.md). The MIT license does not grant distribution or commercial-use rights for `White_Haired_Girl.vrm` or other third-party characters. Review the respective terms and obtain any required permissions before redistributing assets or the packaged application.

## Feedback

This is a developing project. Please report reproducible issues and suggestions through [GitHub Issues](https://github.com/jimmysan98/astra-desktop-assistant/issues). For a bug report, include Windows version, Astra version, steps to reproduce and relevant non-sensitive logs. If you find Astra useful, a star is welcome.
