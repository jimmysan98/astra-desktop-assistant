"""Hidden, local WebView2 integration. Never open audio devices or change user settings."""
import argparse
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
os.environ.update(ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0", ASTRA_PRELOAD_VOICE="0",
                  ASTRA_PRELOAD_CHAT="0", ASTRA_LLM="local", ASTRA_TTS="silero")
import webview
from astra_assistant.app import bridge, config as settings
from astra_assistant.app.runtime import Runtime
from astra_assistant.app.ui_server import AstraUIServer, UI_PREFIX
from astra_assistant.app.voice_access import VoiceAccess
from astra_assistant.app.window_manager import WindowManager


def main(folder):
    original = webview.create_window

    def hidden(**kwargs):
        kwargs.update(hidden=True, focus=False, on_top=False)
        return original(**kwargs)

    manager = WindowManager()
    api = bridge.AstraBridge(window_manager=manager)
    result = []
    settings.config.click_through_on_start = False
    settings.config.voice_id = "xenia"
    settings.USER_CONFIG_FILE = folder / "config.json"
    os.environ["ASTRA_MEMORY_DB"] = str(folder / "memory.db")
    with patch.object(webview, "create_window", hidden):
        avatar, dash = manager.create_windows(js_api=api)
    api.attach_windows(avatar, dash)
    rt = Runtime(None, lambda *_: None)
    class TestDesktop:
        def windows(self):
            return [dict(id=1, title="Тестовое окно", app="demo.exe")]
    rt.services.pc.driver_factory = TestDesktop
    rt.pipeline.avatar_controls = True
    api._runtime = rt
    api._voices = rt.access = VoiceAccess(folder)
    rt.pipeline.tts.access = rt.access
    rt.start()

    def verify():
        try:
            deadline = time.monotonic() + 24
            while time.monotonic() < deadline:
                info = dash.evaluate_js("""[location.protocol, document.readyState,
                  document.querySelector('#agent-status')?.dataset.state,
                  document.querySelectorAll('.voice-card').length,
                  typeof window.pywebview?.api?.get_voice_access]""")
                if info[2:] == ["ready", 6, "function"]:
                    break
                time.sleep(.2)
            print("WebView2 dashboard", info, flush=True)
            assert info[0] == "http:" and info[2:] == ["ready", 6, "function"]
            dash.evaluate_js("""document.querySelector('[data-tab=voice]').click();
                document.querySelector('[data-voice-source=fish]').click(); true""")
            assert dash.evaluate_js("document.querySelectorAll('.voice-card').length") == 9
            assert dash.evaluate_js("document.querySelector('#library-status').textContent.includes('Автономный')")
            dash.evaluate_js("document.querySelector('[data-tab=settings]').click();true")
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                if dash.evaluate_js("document.querySelector('#pf-gain')?.value === '100%'"):
                    break
                time.sleep(.1)
            assert dash.evaluate_js("document.querySelector('#pf-provider')?.disabled")
            dash.evaluate_js("document.querySelector('#pf-name').value='Саша';document.querySelector('#pf-save').click();true")
            deadline = time.monotonic() + 6
            while rt.services.profile["name"] != "Саша" and time.monotonic() < deadline:
                time.sleep(.1)
            assert rt.services.profile["name"] == "Саша"
            assert (folder / "desktop.json").is_file()
            print("WebView profile saved in temporary directory", flush=True)
            print("Fish Audio cards, offline lock and local WS ready", flush=True)
            def wait_for(window, code, label):
                deadline = time.monotonic() + 18
                while time.monotonic() < deadline:
                    if window.evaluate_js(code):
                        return
                    time.sleep(.15)
                raise AssertionError(label)

            dash.evaluate_js("""
                document.querySelector('[data-tab=home]').click();
                document.getElementById('composer-tools-toggle').click();
                document.getElementById('chat-control-pc').click();
                document.getElementById('chat-input-text').value += 'напечатай TEST_PRIVATE_PC';
                document.getElementById('btn-send-chat').click();
                true
            """)
            wait_for(dash, "document.getElementById('pc-review').open", "PC review")
            assert dash.evaluate_js("document.getElementById('pc-window').selectedOptions[0].textContent.includes('demo.exe')")
            assert dash.evaluate_js("!JSON.stringify(localStorage).includes('TEST_PRIVATE_PC')")
            dash.evaluate_js("document.getElementById('pc-allow').click(); true")
            assert dash.evaluate_js("document.getElementById('pc-review').open")
            # The hidden dashboard can defer rendering bubbles. Check the actual
            # terminal event and the redacted archive separately.
            with patch.object(rt.pipeline, "emit", wraps=rt.pipeline.emit) as events:
                dash.evaluate_js("document.getElementById('pc-deny').click(); true")
                wait_for(dash, """!document.getElementById('pc-review').open &&
                    JSON.stringify(localStorage).includes('Локальный просмотр завершён.')""",
                         "PC review cancelled")
                assert any(call.args == ("chat.done",) and "Управление у вас" in call.kwargs["text"]
                           for call in events.call_args_list)
            assert dash.evaluate_js("!JSON.stringify(localStorage).includes('TEST_PRIVATE_PC')")
            print("WebView2 PC review, private input, synthetic approval rejection and cancellation OK", flush=True)

            wait_for(avatar, "window.avatar?.isReady()", "avatar initialization")
            print("Overlay", avatar.evaluate_js("avatar.getViewer().vrm.meta.title"), flush=True)
            wait_for(avatar, "window.avatarController.stream.state === 'ready'", "avatar socket")
            # Observe the actual bridge and both WebViews. Keep the test window hidden
            # and inject only level events, without starting capture or audio playback.
            with patch.object(manager, "show_window") as show:
                avatar.evaluate_js("document.getElementById('avatar-pc-open').click(); true")
                wait_for(dash, "document.getElementById('chat-input-text').value === 'ПК, '", "PC composer")
                show.assert_called_once_with("dashboard")
            assert not rt.core.capture_running()
            rt.pipeline.emit("mic.state", running=True)
            wait_for(avatar, "document.getElementById('avatar-pc').dataset.mode === 'listening'", "listening")
            rt.pipeline.emit("mic.state", running=False)
            wait_for(avatar, "document.getElementById('avatar-pc').dataset.mode === 'idle'", "idle")
            assert not rt.core.capture_running()
            print("WebView2 avatar PC button, composer and microphone state events OK", flush=True)
            # The real WebView/bridge writes only into this disposable profile.
            note = folder / "Идеи.md"
            with patch.object(dash, "create_file_dialog", return_value=(str(note),)) as picker:
                dash.evaluate_js("""
                    document.querySelector('[data-tab=desktop]').click();
                    document.getElementById('btn-note-tab-ideas').click();
                    const note = document.getElementById('sticky-note-content');
                    note.value = 'Проверить [[Astra]]';
                    note.dispatchEvent(new Event('input', {bubbles:true}));
                    document.getElementById('btn-note-markdown').click();
                    true
                """)
                wait_for(dash, "document.getElementById('note-export-status').textContent.includes('Идеи.md')", "Markdown")
                picker.assert_called_once()
                assert note.read_bytes() == 'Проверить [[Astra]]\n'.encode()
                print("Markdown exported from WebView2, temporary file only", flush=True)
            dash.evaluate_js("document.querySelector('[data-tab=model]').click();true")
            wait_for(dash, "document.querySelector('#avatar-model')?.disabled === false", "preview ready")
            if api.get_avatar()["custom"]:
                assert avatar.evaluate_js("avatar.getViewer().vrm.meta.title") == "izzkomi w v1"
                assert dash.evaluate_js("document.querySelector('#model-preview-status').textContent.includes('White_Haired_Girl')")
            for item in reversed(api.get_avatar_library()):
                model = item["model"]
                assert model in ("kujira", "white-haired-girl")
                selector = f"#avatar-model [data-model={model}]"
                dash.evaluate_js(f"document.querySelector('{selector}').click();true")
                wait_for(dash, f"document.querySelector('{selector}').getAttribute('aria-current') === 'true'", model)
                wait_for(avatar, f"avatar.isReady() && avatar.getViewer().model === '{model}'", model)
                assert rt.services.avatar_model == model
                print("Overlay and preview switched", model, flush=True)
            # Enter from the actual dashboard, including the native bridge after
            # each page change. Never execute any of the template actions.
            assert dash.evaluate_js("location.pathname") == f"/{UI_PREFIX}dashboard/dashboard.html"
            for preset, count in (("scenario_morning", 3), ("flow_guard", 5), ("flow_work_mode", 4)):
                wait_for(dash, "document.querySelectorAll('#workshop-templates a').length === 3", "templates")
                dash.evaluate_js(f"""document.querySelector('[data-tab=workshop]').click();
                    document.querySelector('[data-preset={preset}]').click(); true""")
                wait_for(dash, "!!window.flowEditor && !!window.pywebview?.api?.execute_flow", preset)
                info = dash.evaluate_js("""(() => {
                    const nodes = [...document.querySelectorAll('.flow-node')];
                    const area = document.getElementById('canvas-viewport').getBoundingClientRect();
                    return [
                      nodes.length, document.getElementById('flow-canvas-empty').hidden,
                      document.querySelectorAll('#flow-node-library .palette-item').length >= 14,
                      [...document.querySelectorAll('[data-flow-icon]')].every(el => el.querySelector('svg')),
                      nodes.every(el => {
                        const box = el.getBoundingClientRect();
                        return box.left >= area.left && box.top >= area.top && box.right <= area.right
                          && box.bottom <= area.bottom && el.querySelector('.node-summary');
                      }),
                      !document.getElementById('btn-execute-flow').disabled,
                    ];
                })()""")
                print("WebView2 workshop", preset, info, flush=True)
                assert info == [count, True, True, True, True, True]
                dash.evaluate_js("document.querySelector('.flow-back').click(); true")
            result.append(True)
        finally:
            avatar.destroy()
            dash.destroy()

    try:
        webview.start(verify, http_server=True, server=AstraUIServer, private_mode=True,
                      storage_path=str(folder / "browser"))
    finally:
        rt.close()
    assert result == [True]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--without-personal", action="store_true",
                        help="Simulate a clean checkout without the private VRM")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        if args.without_personal:
            settings.MODELS_DIR = Path(tmp) / "absent"
        main(Path(tmp))
