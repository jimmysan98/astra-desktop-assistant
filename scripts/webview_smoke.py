"""Hidden, local WebView2 integration. Never open audio devices or change user settings."""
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

            wait_for(avatar, "window.avatar?.isReady()", "avatar initialization")
            print("Overlay", avatar.evaluate_js("avatar.getViewer().vrm.meta.title"), flush=True)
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
                wait_for(dash, f"document.querySelector('{selector}').getAttribute('aria-pressed') === 'true'", model)
                wait_for(avatar, f"avatar.isReady() && avatar.getViewer().model === '{model}'", model)
                assert rt.services.avatar_model == model
                print("Overlay and preview switched", model, flush=True)
            result.append(True)
        finally:
            avatar.destroy()
            dash.destroy()

    try:
        webview.start(verify, http_server=True, private_mode=True, storage_path=str(folder / "browser"))
    finally:
        rt.close()
    assert result == [True]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        main(Path(tmp))
