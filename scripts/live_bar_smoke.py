"""Offline WebView2 + native hub test, hidden by default. --overlay shows only
the test UI. --input additionally uses a separate disposable Edit control."""
import argparse
from contextlib import nullcontext
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))


def run(home, *, overlay=False, test_input=False):
    os.environ.update(USERPROFILE=str(home), ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0",
                      ASTRA_PRELOAD_VOICE="0", ASTRA_MEMORY_DB=str(home / "chats.db"))
    import webview
    from astra_assistant.app import bridge, config
    from astra_assistant.app.ui_server import AstraUIServer
    from astra_assistant.app.window_manager import WindowManager

    config.USER_CONFIG_FILE = home / "config.json"
    config.config.click_through_on_start = False
    manager = WindowManager()
    api = bridge.AstraBridge(window_manager=manager)
    original = webview.create_window

    def hidden(**options):
        # WebView2's transparent mode explicitly shows its form on navigation.
        options.update(hidden=True, focus=False, on_top=False, transparent=False)
        return original(**options)

    edits = []

    class Editor:
        def foreground(self):
            return 2

        def windows(self, *, only=None):
            return [r for r in (dict(id=1, title="Неактивное", app="demo.exe"),
                                dict(id=2, title="Тест", app="notepad.exe"))
                    if not only or r["id"] == only]

        def watch(self, cancel):
            return nullcontext()

        def focus(self, hwnd, cancel):
            assert hwnd == 2 and not cancel.is_set()

        def area(self, hwnd):
            return 100, 100, 800, 600

        def perform(self, action, hwnd, area, cancel):
            self.focus(hwnd, cancel)
            edits.append(action)

    if not overlay:
        manager.overlay.remember_foreground = lambda *args: None
    with (nullcontext() if overlay else patch.object(webview, "create_window", hidden)):
        avatar, dashboard = manager.create_windows(js_api=api, compact=True)
    api.attach_windows(avatar, dashboard)
    api.start_background_workers()
    rt = api._runtime
    assert rt.native and rt.services.pc.live
    rt.services.save(profile=dict(rt.services.profile, volume=0), avatar="2.5d",
                     avatar_model="kujira", avatar_scale=115)
    manager.overlay.restore(rt.services.avatar_anchor, rt.services.avatar_scale)
    rt.services.pc.driver_factory = Editor
    rt.services.pc.show_review = None
    bar = manager.command_bar._window
    passed = []

    def until(win, expression, timeout=22):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if win.evaluate_js(expression):
                return
            time.sleep(.08)
        print("WebView2", win.evaluate_js("[document.readyState, document.hidden, typeof window.astraBar,"
                                          "typeof window.pywebview?.api?.state, typeof window.avatarController,"
                                          "innerWidth, innerHeight]"),
              "overlay", manager.overlay.get_state(), "bar ready", manager.command_bar._ready, flush=True)
        raise RuntimeError("WebView2 timeout waiting for " + expression)

    def verify():
        try:
            until(dashboard, "document.querySelector('#agent-status')?.dataset.state === 'ready'")
            until(bar, "window.astraBar && !document.querySelector('#microphone').disabled")
            assert bar.evaluate_js("document.querySelector('#mode').textContent") == "Сразу"
            assert bar.evaluate_js("typeof window.pywebview.api.get_ws_config") == "undefined"
            print("PASS | command bar + dashboard + native hub", flush=True)
            until(avatar, "window.avatar?.isReady() && avatar.getViewer().model === 'kujira'")
            until(bar, "document.querySelector('#star').naturalWidth > 0")
            assert avatar.evaluate_js("document.querySelector('#avatar-pc').hidden && avatarController.commandBar")
            assert manager.overlay.get_state()["scale"] == 115
            with patch.object(manager, "show_window", wraps=manager.show_window if overlay else None) as show:
                bar.evaluate_js("document.getElementById('avatar').click(); true")
                until(bar, "document.getElementById('avatar').title.includes('Kujira')")
                for _ in range(40):
                    if show.called:
                        break
                    time.sleep(.05)
                show.assert_called_once_with("avatar")
            print("PASS | Kujira viewer + avatar shortcut + saved scale", flush=True)
            if overlay:
                import win32gui as gui
                import win32api as api32
                screen = manager.overlay
                panel = manager.command_bar
                print("Overlay", screen.get_state(), "native", bool(screen.hwnd), bool(panel._hwnd),
                      "viewer", avatar.evaluate_js("[document.hidden, avatarController.container.hidden, "
                        "typeof pywebview.api.position_pc_bar, innerWidth, innerHeight]"), flush=True)
                for _ in range(90):
                    if screen.running and screen._bar_anchor and panel._hwnd:
                        break
                    time.sleep(.05)

                def geometry():
                    assert screen.running, screen.get_state()
                    assert screen._bar_anchor, screen.get_state()
                    assert gui.IsWindowVisible(screen.hwnd) and gui.IsWindowVisible(panel._hwnd)
                    ax, ay, ar, ab = gui.GetWindowRect(screen.hwnd)
                    bx, by, br, bb = gui.GetWindowRect(panel._hwnd)
                    work = api32.GetMonitorInfo(api32.MonitorFromWindow(screen.hwnd, 2))["Work"]
                    assert bx >= work[0] and by >= work[1] and br <= work[2] and bb <= work[3]
                    cx, cy = screen._bar_anchor
                    assert bx < ax + cx * (ar - ax) < br
                    assert abs(bb - (ay + cy * (ab - ay))) < 10, (bb, ay, cy, ab)
                    assert not bar.evaluate_js("document.body.scrollHeight > innerHeight")
                    print("PASS | dock", screen.pose, "avatar", (ax, ay, ar, ab),
                          "panel", (bx, by, br, bb), "work", work, flush=True)

                time.sleep(.55)
                geometry()
                import threading
                target = gui.GetWindowRect(panel._hwnd)
                point = ((target[0] + target[2]) // 2, (target[1] + target[3]) // 2)
                flag = threading.Event()
                try:
                    screen.make_room((point,), flag)
                    hit = gui.WindowFromPoint(point)
                    assert not hit or gui.GetAncestor(hit, 2) not in (screen.hwnd, panel._hwnd)
                    assert gui.GetWindowRect(panel._hwnd) != target
                finally:
                    screen.make_room((), flag)
                time.sleep(.3)
                assert abs(gui.GetWindowRect(panel._hwnd)[0] - target[0]) < 12
                print("PASS | temporary move of avatar and controls, no system mouse action", flush=True)
                bar.evaluate_js("document.querySelector('#options').click();true")
                until(bar, "innerHeight > 250 && !document.getElementById('settings').hidden")
                assert not bar.evaluate_js("document.body.scrollHeight > innerHeight")
                bar.evaluate_js("document.querySelector('#options').click();true")
                until(bar, "innerHeight < 125")
                screen.place("taskbar_sit")
                until(avatar, "avatarController.pose === 'sitting'")
                time.sleep(.7)
                geometry()
                screen.place("free")
                until(avatar, "avatarController.pose === 'standing'")
                time.sleep(.55)
                geometry()
                bar.evaluate_js("document.getElementById('hide').click();true")
                until(avatar, "!document.querySelector('#restore-commands').hidden")
                assert not gui.IsWindowVisible(panel._hwnd)
                avatar.evaluate_js("document.getElementById('restore-commands').click(); true")
                until(avatar, "document.querySelector('#restore-commands').hidden")
                until(bar, "!document.hidden && document.activeElement.id === 'request'")
                time.sleep(.2)
                geometry()
                print("PASS | expand, move, collapse, restore and keyboard focus", flush=True)
            dashboard.evaluate_js("document.getElementById('chat-input-text').value = 'Черновик'; true")

            def send(text):
                import json
                bar.evaluate_js("document.getElementById('request').value = " + json.dumps(text) +
                                ";document.getElementById('command').requestSubmit();true")

            send("Напечатай «Проверка 42»")
            until(bar, "document.querySelector('#status').textContent === 'Готово.'")
            assert edits == [dict(action="type", text="Проверка 42")]
            assert not dashboard.evaluate_js("document.querySelector('#pc-review').open")
            assert dashboard.evaluate_js("document.querySelector('#chat-input-text').value") == "Черновик"
            assert not dashboard.evaluate_js("JSON.stringify(localStorage).includes('Проверка 42')")
            print("PASS | direct text + focus + private history + draft", flush=True)
            # Exercise only a synthetic disclosure. No keys, images or network
            # calls are available in either branch of this smoke test.
            with (patch.dict(rt.services.profile, provider="openai", model="test-model"),
                  patch("astra_assistant.app.pc_control.offline", return_value=False),
                  patch.object(rt.services.keys, "require", side_effect=AssertionError) as keys,
                  patch("astra_assistant.app.pc_vision.observe", side_effect=AssertionError) as observe):
                send("Что видишь в окне?")
                if overlay:
                    until(bar, "!document.querySelector('#permission').hidden && innerHeight > 190")
                    assert bar.evaluate_js("document.querySelector('#notice').textContent.includes('test-model')")
                    assert not dashboard.evaluate_js("document.querySelector('#pc-review').open")
                    bar.evaluate_js("document.querySelector('#deny').click(); true")
                    until(bar, "document.querySelector('#permission').hidden && innerHeight < 125")
                else:
                    until(dashboard, "document.querySelector('#pc-review').open")
                    assert dashboard.evaluate_js("document.querySelector('#pc-window').closest('.pc-choice').hidden")
                    assert dashboard.evaluate_js("!document.querySelector('#pc-remember-label').hidden")
                    dashboard.evaluate_js("document.querySelector('#pc-deny').click(); true")
                    until(dashboard, "!document.querySelector('#pc-review').open")
                until(bar, "document.querySelector('#stop').hidden")
                keys.assert_not_called()
                observe.assert_not_called()
                assert not rt.services.pc_cloud and len(edits) == 1
            print("PASS | fixed target + denial without capture, model request or stored consent", flush=True)
            bar.evaluate_js("document.querySelector('#options').click();true")
            until(bar, "!document.querySelector('#settings').hidden")
            bar.evaluate_js("document.querySelector('[data-mode=review]').click();true")
            until(bar, "document.querySelector('#mode').textContent === 'С проверкой'")
            send("В Блокноте нажми Enter")
            until(dashboard, "document.querySelector('#pc-review').open")
            assert dashboard.evaluate_js("document.querySelector('#pc-window').options.length") == 1
            bar.evaluate_js("document.querySelector('#stop').click(); true")
            until(dashboard, "!document.querySelector('#pc-review').open")
            assert not rt.services.pc.active and len(edits) == 1
            print("PASS | mode change + Stop during a review", flush=True)
            if test_input:
                bar.evaluate_js("document.querySelector('#options').click();true")
                until(bar, "!document.querySelector('#settings').hidden")
                bar.evaluate_js("document.querySelector('[data-mode=direct]').click();true")
                until(bar, "document.querySelector('#mode').textContent === 'Сразу'")
                from live_input_smoke import exercise_input
                exercise_input(manager, rt, send, until)
            passed.append(True)
        finally:
            print("Final status", bar.evaluate_js("document.querySelector('#status')?.textContent"), flush=True)
            manager.close_all()

    try:
        webview.start(verify, http_server=True, server=AstraUIServer, private_mode=True,
                      storage_path=str(home / "browser"))
    finally:
        api.stop_background_workers()
    assert passed == [True]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--overlay", action="store_true")
    parser.add_argument("--input", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="Astra-Bar-", ignore_cleanup_errors=True) as path:
        run(Path(path), overlay=args.overlay or args.input, test_input=args.input)
