"""Hidden, local WebView2 integration. Never open audio devices or change user settings."""
import argparse
import asyncio
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
os.environ.update(ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0", ASTRA_PRELOAD_VOICE="0",
                  ASTRA_PRELOAD_CHAT="0", ASTRA_LLM="local", ASTRA_TTS="silero")
import webview
from astra_assistant.app import bridge, config as settings, pc_control, pc_vision
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.runtime import Runtime
from astra_assistant.app.ui_server import AstraUIServer, UI_PREFIX
from astra_assistant.app.voice_access import VoiceAccess
from astra_assistant.app.window_manager import WindowManager


def main(folder, *, native=False, check_input=""):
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
    core = None
    if native:
        from astra_assistant.app.core_ffi import streaming_core
        core = streaming_core()
        assert core is not None, "Build astra_core API v1 before running --native"
        print("WebView2 native core API", core.API_VERSION, flush=True)
    rt = Runtime(core, lambda *_: None)
    class TestDesktop:
        def use_independent_input(self, ids):
            self.independent_ids = ids

        def windows(self):
            return [dict(id=1, title="Тестовое окно", app="demo.exe")]

        def watch(self, cancel):
            return nullcontext()

        def check(self, hwnd, cancel):
            assert hwnd == 1 and not cancel.is_set()

        focus = check

        def field(self, hwnd):
            return 2

        def capture(self, hwnd, cancel):
            from PIL import Image, ImageDraw, ImageFont
            self.check(hwnd, cancel)
            image = Image.new("RGB", (1440, 810), "white")
            ImageDraw.Draw(image).text((460, 320), "Astra 123", fill="black",
                                       font=ImageFont.truetype("arial.ttf", 50))
            return image, (0, 0, *image.size)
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
            dpr = dash.evaluate_js("window.devicePixelRatio")
            expected_scale = os.environ.get("ASTRA_TEST_WEBVIEW_DPR")
            if expected_scale:
                assert abs(dpr - float(expected_scale)) < .01, (dpr, expected_scale)
            print("WebView2 dashboard scale", dpr, flush=True)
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
            if check_input:
                assert native and hasattr(core, "audio_inputs")
                desired = json.dumps(check_input)
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    if dash.evaluate_js("document.querySelector('#pf-microphone')?.disabled === false"):
                        break
                    time.sleep(.05)
                assert dash.evaluate_js(f"""(() => {{
                    const input = document.querySelector('#pf-microphone');
                    if (!input || input.disabled || document.querySelector('#pf-devices').disabled) return false;
                    input.value = {desired};
                    input.dispatchEvent(new Event('change'));
                    return input.value === {desired} && !input.selectedOptions[0].textContent.includes('недоступен');
                }})()""")
            dash.evaluate_js("document.querySelector('#pf-name').value='Саша';document.querySelector('#pf-save').click();true")
            deadline = time.monotonic() + 6
            while rt.services.profile["name"] != "Саша" and time.monotonic() < deadline:
                time.sleep(.1)
            assert rt.services.profile["name"] == "Саша"
            if check_input:
                assert rt.services.profile["microphone"] == check_input
                state = api.get_audio_input_state(refresh=True)
                assert state["available"] and not state["running"] and state["active"] == check_input
                assert core.audio_input_info(check_input)[0] == check_input and not core.capture_running()
                print("PASS | native microphone selection and refresh without audio capture", flush=True)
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
            assert dash.evaluate_js("""!document.querySelector('#pc-input-choice').hidden &&
                document.querySelector('#pc-independent').checked""")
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

            # Supply the sole synthetic window as the fixture's choice. The actual
            # preview and denial pass through WebView2. TestDesktop has no input API.
            original_emit = rt.pipeline.emit
            def choose_fixture(kind, **payload):
                if kind == "pc.review" and not payload["preview"]:
                    assert payload["windows"] == ["demo.exe — Тестовое окно"] and not payload["cloud"]
                    assert api.resolve_pc_review(payload["token"], 0)
                    return
                original_emit(kind, **payload)

            with patch.object(rt.pipeline, "emit", choose_fixture):
                wait_for(dash, "!document.querySelector('#btn-send-chat').disabled", "next PC request")
                dash.evaluate_js("""
                    document.querySelector('#composer-tools-toggle').click();
                    document.querySelector('#composer-tools [data-visual-pc]').click(); true
                """)
                assert dash.evaluate_js("document.querySelector('#chat-input-text').value === 'ПК, задача: '")
                dash.evaluate_js("""
                    document.querySelector('#chat-input-text').value = 'Кликни по надписи 123';
                    document.querySelector('#btn-send-chat').click(); true
                """)
                wait_for(dash, """document.querySelector('#pc-review').open &&
                    !document.querySelector('#pc-picture span').hidden &&
                    !document.querySelector('#pc-zoom').hidden""", "local OCR point")
                dash.evaluate_js("document.querySelector('#pc-zoom').click(); true")
                assert dash.evaluate_js("document.querySelector('#pc-picture img').clientWidth === 1440")
                dash.evaluate_js("document.querySelector('#pc-deny').click(); true")
                wait_for(dash, """!document.querySelector('#pc-picture img').hasAttribute('src') &&
                    document.querySelector('#btn-stop-chat').hidden""", "preview released")
            print("WebView2 visual task, Windows OCR on fixture, zoom and cancellation OK", flush=True)

            # Replay recognized phrases against the real voice router, runtime
            # and dashboard. This fixture never opens a microphone or a chat.
            class SelectedDesktop(TestDesktop):
                def area(self, hwnd):
                    return (0, 0, 1440, 810)

                def selected_text(self, hwnd, cancel):
                    self.check(hwnd, cancel)
                    return "PRIVATE_SELECTION_PC10"

                def begin_task(self, ids, cancel):
                    assert ids == (1,) and not cancel.is_set()

                def conversation_controls(self, hwnd, cancel):
                    from astra_assistant.app.pc_access import Control
                    self.check(hwnd, cancel)
                    return [
                        Control("Text", "Тестовый чат", (150, 42, 230, 48), (1,)),
                        Control("Edit", "Сообщение", (150, 720, 800, 45), (2,), False, ""),
                    ]

            voice_done = threading.Event()
            replies = []
            def fixture_event(kind, **payload):
                choose_fixture(kind, **payload)
                if kind == "chat.done":
                    replies.append(payload.get("text", ""))
                    voice_done.set()

            with (patch.object(rt.services.pc, "driver_factory", SelectedDesktop),
                  patch.object(rt.pipeline, "emit", fixture_event),
                  patch.dict(rt.services.profile, wake_name="Астра", wake_only=False, volume=0),
                  patch.object(rt.core, "capture_running", return_value=True),
                  patch.object(rt.core, "write_pcm", return_value=True)):
                for sentence, expected in [
                    ("посмотри", "PRIVATE_SELECTION_PC10"),
                    ("астра посмотрю что тут написано я это выделил", "PRIVATE_SELECTION_PC10"),
                    ("ты можешь проводя клавиатурой мышкой", "могу управлять мышью"),
                ]:
                    voice_done.clear()
                    rt.loop.call_soon_threadsafe(rt.handle, dict(type="speech", text=sentence), b"")
                    assert voice_done.wait(6) and expected in replies[-1], replies
                wait_for(dash, "!document.querySelector('#btn-send-chat').disabled", "finished voice tests")
                assert dash.evaluate_js("!JSON.stringify(localStorage).includes('PRIVATE_SELECTION_PC10')")
                print("PASS | three voice transcripts, local selection and capabilities through runtime", flush=True)

                # No desktop pixels, microphone, cloud credentials or model calls.
                # Run the real display selector, JPEG/OCR, local detector and stop button.
                from PIL import Image, ImageGrab
                from astra_assistant.app import displays
                rows = [dict(id="first", label="Экран 1", primary=True),
                        dict(id="second", label="Экран 2", primary=False)]
                async def silent(*args):
                    yield PcmChunk(bytes(960), 24000)

                with (patch.object(displays, "list_displays", return_value=rows),
                      patch.object(displays, "grab", side_effect=lambda _: Image.new("RGB", (480, 320), "blue")) as grab,
                      patch.object(ImageGrab, "grab", side_effect=AssertionError("No real screen")),
                      patch.object(rt.pipeline.tts, "synthesize_stream", silent)):
                    dash.evaluate_js("document.getElementById('composer-tools-toggle').click(); true")
                    wait_for(dash, "document.querySelector('#screen-display').options.length === 2", "monitor list")
                    dash.evaluate_js("""
                        document.getElementById('screen-display').value = 'second';
                        document.getElementById('screen-display').dispatchEvent(new Event('change')); true
                    """)
                    wait_for(dash, "!document.querySelector('#screen-start').disabled", "display selection")
                    assert api.screen_status()["selected"] == "second"
                    dash.evaluate_js("document.getElementById('screen-start').click(); true")
                    wait_for(dash, "!document.querySelector('#screen-active').hidden", "screen mode")
                    assert api.screen_status()["remaining"] > 0 and not api.screen_status()["enabled"]
                    voice_done.clear()
                    rt.loop.call_soon_threadsafe(rt.handle, dict(type="speech", text="Астра, какой цвет?"), b"")
                    assert voice_done.wait(8) and "синий" in replies[-1] and "недоступно" not in replies[-1], replies
                    grab.assert_called_once_with("second")
                    dash.evaluate_js("document.getElementById('screen-stop').click(); true")
                    wait_for(dash, "document.querySelector('#screen-active').hidden", "screen mode stopped")
                    assert not api.screen_status()["remaining"]
                print("PASS | synthetic secondary display, offline image recognition and stop", flush=True)

                dash.evaluate_js("""
                    document.querySelector('#composer-tools-toggle').click();
                    document.querySelector('#chat-messenger').click();
                    document.querySelector('#message-chat').value = 'Тестовый чат';
                    document.querySelector('#message-text').value = 'PRIVATE_DRAFT_PC10';
                    document.querySelector('#message-prepare').click();
                    document.querySelector('#btn-send-chat').click(); true
                """)
                wait_for(dash, """document.querySelector('#pc-review').open &&
                    document.querySelector('#pc-title').textContent.includes('Проверьте чат') &&
                    document.querySelector('#pc-description').textContent.includes('PRIVATE_DRAFT_PC10') &&
                    document.querySelector('#pc-description').textContent.includes('Тестовый чат') &&
                    !document.querySelector('#pc-picture span').hidden""", "draft review and recipient")
                wait_for(dash, """(() => {
                    const dialog = document.getElementById('pc-review');
                    const bounds = dialog.getBoundingClientRect();
                    const cancel = document.getElementById('pc-deny').getBoundingClientRect();
                    const approve = document.getElementById('pc-allow').getBoundingClientRect();
                    return bounds.left >= 0 && bounds.right <= innerWidth + 1 &&
                      dialog.scrollWidth <= dialog.clientWidth + 1 &&
                      [cancel, approve].every(b => b.width > 0 && b.height > 0 &&
                         b.left >= 0 && b.right <= innerWidth + 1 && b.top >= 0 && b.bottom <= innerHeight + 1);
                })()""", "visible cancel and approval controls")
                dash.evaluate_js("document.querySelector('#pc-deny').click(); true")
                wait_for(dash, """!document.querySelector('#pc-review').open &&
                    document.querySelector('#btn-stop-chat').hidden &&
                    !document.querySelector('#pc-picture img').hasAttribute('src')""", "draft cancellation")
                assert dash.evaluate_js("!JSON.stringify(localStorage).includes('PRIVATE_DRAFT_PC10')")
                print("PASS | local messenger form, recipient, review, cancellation and privacy", flush=True)

            wait_for(avatar, "window.avatar?.isReady()", "avatar initialization")
            print("Overlay", avatar.evaluate_js("avatar.getViewer().vrm.meta.title"), flush=True)
            wait_for(avatar, "window.avatarController.stream.state === 'ready'", "avatar socket")
            # No external provider or native desktop. Exercise the real automatic
            # grant RPC, switch in memory, stall a synthetic response, then stop.
            class TwoWindows(TestDesktop):
                def windows(self):
                    return super().windows() + [dict(id=9, app="notes.exe", title="AUTO_PRIVATE_TARGET")]

                def begin_task(self, ids, cancel):
                    assert ids == (1, 9)
                    assert self.independent_ids == ids and cancel.independent
                    self.hwnd = 1

                def check(self, hwnd, cancel):
                    assert self.hwnd == hwnd and not cancel.is_set()

                def switch(self, source, dest, cancel):
                    self.check(source, cancel)
                    assert dest == 9
                    self.hwnd = dest

            cloud_waiting, cloud_closed = threading.Event(), threading.Event()
            async def synthetic_model(**params):
                assert "отдельный ввод" in params["messages"][0]["content"]
                data = json.loads(params["messages"][1]["content"])
                if data["current_window"] == 1:
                    yield '{"action":"switch","window":2}'
                else:
                    try:
                        cloud_waiting.set()
                        await asyncio.Event().wait()
                    finally:
                        cloud_closed.set()

            with (patch.object(rt.services.pc, "driver_factory", TwoWindows),
                  patch.dict(rt.services.profile, provider="openai", model="in-memory"),
                  patch.object(rt.services.keys, "require", return_value="fixture"),
                  patch.object(rt.services.cloud, "stream", synthetic_model),
                  patch.object(pc_control, "offline", return_value=False),
                  patch.object(pc_vision, "offline", return_value=False)):
                dash.evaluate_js("""
                    document.querySelector('#chat-input-text').value = 'ПК, задача: перенеси AUTO_PRIVATE_QUERY';
                    document.querySelector('#btn-send-chat').click(); true
                """)
                wait_for(dash, "document.querySelector('#pc-review').open && document.querySelector('#pc-auto').checked",
                         "automatic mode on dashboard")
                assert dash.evaluate_js("typeof window.pywebview.api.start_pc_task === 'function'")
                dash.evaluate_js("""
                    document.querySelector('#pc-window').value = '0';
                    document.querySelector('#pc-window').dispatchEvent(new Event('change'));
                    document.querySelector('#pc-window-list input').click();
                    document.querySelector('#pc-allow').click(); true
                """)
                assert rt.services.pc.active and rt.services.pc._pending
                token = json.dumps(rt.services.pc._pending.token)
                # This fixture has no perform method. Call the same bridge after
                # proving that an untrusted DOM click did not grant control.
                assert dash.evaluate_js("document.querySelector('#pc-independent').checked")
                dash.evaluate_js(f"window.pywebview.api.start_pc_task({token}, [0,1], true); true")
                wait_for(avatar, "document.querySelector('#avatar-pc-open span').textContent.includes('1')",
                         "automatic step counter")
                assert cloud_waiting.wait(4)
                avatar.evaluate_js("window.pywebview.api.stop_pc_control(); true")
                assert cloud_closed.wait(4)
                wait_for(dash, "!document.querySelector('#pc-review').open && document.querySelector('#btn-stop-chat').hidden",
                         "stop during simulated inference")
                assert not rt.services.pc.active
                assert dash.evaluate_js("!JSON.stringify(localStorage).includes('AUTO_PRIVATE_')")
            print("WebView2 independent input grant, synthetic switch, avatar progress, stop and privacy OK", flush=True)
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
            # Use the actual dashboard, native caption bridge and avatar. No
            # shell launch, audio device or live speech is needed for this turn.
            api._bind_avatar_controls(rt)
            avatar.evaluate_js("""
                window.__spoken = [];
                const receive = avatarController.receive.bind(avatarController);
                avatarController.receive = message => {
                  if (message.caption) window.__spoken.push(message.caption.text);
                  receive(message);
                }; true
            """)
            release = threading.Event()
            async def speech(*_):
                yield PcmChunk(bytes(960), 24000)
                if not await asyncio.to_thread(release.wait, 10):
                    raise RuntimeError("WebView did not receive the caption")
            # The PyO3 core drains by writing a silent tail through write_pcm.
            drain = (patch.object(rt.core, "drain_playback", return_value=True)
                     if hasattr(rt.core, "drain_playback") else nullcontext())
            with (patch.dict(rt.services.profile, wake_name="Астр", volume=100),
                  patch.object(rt.pipeline.tts, "synthesize_stream", speech),
                  patch.object(rt.core, "write_pcm", return_value=True),
                  drain,
                  patch.object(os, "startfile") as launch):
                try:
                    dash.evaluate_js("""
                        const input = document.getElementById('chat-input-text');
                        input.value = 'астра открой браузер';
                        input.dispatchEvent(new Event('input', { bubbles: true }));
                        document.getElementById('btn-send-chat').click(); true
                    """)
                    wait_for(avatar, "window.__spoken.includes('Сейчас открою браузер.')", "local caption")
                    launch.assert_not_called()
                finally:
                    release.set()
                wait_for(avatar, "window.__spoken.at(-1) === ''", "caption finished")
                wait_for(dash, "JSON.stringify(localStorage).includes('Windows приняла команду запуска')",
                         "launch receipt")
                launch.assert_called_once_with(str(settings.UI_DIR / "browser_start.html"))
            print("WebView2 short name, synchronized caption and browser dispatch receipt OK", flush=True)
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
    parser.add_argument("--native", action="store_true", help="Use the release PyO3 WebSocket hub")
    parser.add_argument("--check-input", default="", help="Verify an exact WASAPI name without opening a stream")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="Астра тест ", ignore_cleanup_errors=True) as tmp:
        if args.without_personal:
            settings.MODELS_DIR = Path(tmp) / "absent"
        main(Path(tmp), native=args.native, check_input=args.check_input)
