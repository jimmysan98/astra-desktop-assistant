"""Open only the dashboard in WebView2 with an ephemeral, inert test bridge.

Run with .venv/Scripts/python.exe -X utf8 scripts/qa_dashboard_s15.py
Use the window titled "Astra S1.5 QA" with agent-desktop. No real desktop API.
"""
from __future__ import annotations

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import shutil
import subprocess
import time
from tempfile import TemporaryDirectory
from threading import Event, Thread

import webview

TITLE = "Astra S1.5 QA"


def capture_test_window(args, profile):
    """Use agent-desktop in observation mode, limited to the window of this exact process."""
    cli = shutil.which("agent-desktop.cmd") or shutil.which("agent-desktop")
    if not cli:
        raise RuntimeError("Требуется agent-desktop в PATH.")
    environment = dict(os.environ, AGENT_DESKTOP_HOME=str(Path(profile) / "qa-desktop"))

    def observe(*params):
        result = subprocess.run([cli, *params], env=environment, capture_output=True, encoding="utf-8",
                                timeout=25, cwd=args.capture_dir, creationflags=subprocess.CREATE_NO_WINDOW)
        response = json.loads(result.stdout)
        if result.returncode or not response.get("ok"):
            raise RuntimeError(f"agent-desktop {params[0]} — {response.get('error', {}).get('code', 'error')}")
        return response["data"]

    args.capture_dir.mkdir(parents=True, exist_ok=True)
    status = observe("status")
    if not status["state_root_privacy"]["ok"] or status["permissions"]["accessibility"]["state"] != "granted":
        raise RuntimeError("agent-desktop требует доступ к UI Automation и приватную папку в TEMP.")
    windows = [w for w in observe("list-windows", "--app", "python")
               if w["pid"] == os.getpid() and w["title"] == TITLE and w["visible"]]
    if len(windows) != 1:
        raise RuntimeError("Не удалось однозначно определить окно QA.")
    target = ["--window-id", windows[0]["id"]]
    expected = {"flows": "button:Новая команда", "workshop": "link:Новый сценарий",
                "editor": "button:Симуляция", "model": "button:Помахать"}
    tree = observe("snapshot", "-i", *target, "--max-depth", "35", "--timeout-ms", "6000",
                   "--wait-for", expected[args.page], "--wait-timeout", "8000")
    if not tree["complete"] or tree["window"]["title"] != TITLE:
        raise RuntimeError("Неполный снимок тестового окна.")
    label = "-empty" if args.empty else "-long" if args.long else "-time" if args.inspector else ""
    if args.page == "model":
        label = ("-lying" if args.lying else "") + ("-taskbar" if args.taskbar else "")
    zoom = "-125" if args.zoom != 1 else ""
    filename = f"webview2-{args.page}{label}-{args.width}x{args.height}{zoom}.png"
    image = observe("screenshot", *target, filename)
    if not (args.capture_dir / filename).is_file():
        raise RuntimeError("Снимок окна не сохранён.")
    print(f"{filename} · {image['width']}×{image['height']} px · {tree['ref_count']} элементов UIA")


class DemoBridge:
    def __init__(self, empty, long=False):
        self._commands = [] if empty else [
            dict(phrase="Пора за работу", action="say", target="Давай начнём с самого важного.", enabled=True),
            dict(phrase="Открой почту", action="url", target="https://example.org/mail", enabled=True),
            dict(phrase="Хочу играть", action="steam", target="570", enabled=False),
            dict(phrase="Запусти редактор", action="app", target=r"C:\Мои программы\Редактор.exe", enabled=True),
        ]
        if long:
            self._commands.extend(dict(phrase=f"Прочитай заметку номер {i+1}", action="say",
                                       target="Подготовить список дел.", enabled=bool(i % 3)) for i in range(12))

    def get_avatar(self):
        return dict(kind="2.5d", model="kujira", label="Kujira", pose="sitting")

    def get_avatar_library(self):
        items = [dict(kind="2.5d", model="kujira", label="Kujira")]
        if (Path(__file__).resolve().parents[1] / "ui/avatar/assets/models/White_Haired_Girl.vrm").is_file():
            items.insert(0, dict(kind="3d", model="white-haired-girl", label="White_Haired_Girl"))
        return items

    def get_overlay_state(self):
        return dict(pose="sitting", anchor="window", seat="window", scale=100)

    def set_avatar_anchor(self, anchor, feet):
        pose = "lying" if anchor in ("window_lie", "taskbar_lie") else (
            "sitting" if anchor in ("window", "taskbar_sit") else "standing")
        return dict(anchor=anchor, pose=pose, seat=anchor)

    def get_commands(self):
        return self._commands

    def save_commands(self, rows):
        self._commands = rows
        return {"ok": True}

    def run_command(self, phrase):
        return {"ok": True, "message": "Тестовая команда. Действие не выполнялось."}

    def choose_command_file(self):
        return r"C:\Мои программы\Редактор.exe"

    def execute_flow(self, graph):
        return {"success": False, "error": "В тестовом окне запуск отключён.", "executed_nodes": [], "log": []}

    def get_profile(self):
        return dict(name="", city="", persona="", provider="none", model="", volume=100,
                    microphone="", wake_name="Астра", wake_only=True, memory=False, web=False,
                    auto_city=False, offline=True, native=False, keys={}, mcp_url="", mcp_tools="", folder="")

    def get_settings(self):
        return dict(theme="obsidian", mode="chat", voice="xenia")

    def get_audio_input_state(self, refresh=False):
        return dict(devices=[], default="", selected="", active="", running=False, available=False, native=False, error="")

    def get_offline_stt_state(self):
        return dict(available=False, running=False, error="")

    def get_click_through(self):
        return False


class Assets(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def list_directory(self, path):
        self.send_error(404)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "connect-src 'self' blob:; img-src 'self' data: blob:; font-src 'self' data:")
        super().end_headers()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, default=1080)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--page", choices=("flows", "workshop", "editor", "model"), default="flows")
    parser.add_argument("--long", action="store_true", help="Use a 16-command list")
    parser.add_argument("--inspector", action="store_true", help="Inspect a time range node")
    parser.add_argument("--taskbar", action="store_true", help="Use the simulated taskbar")
    parser.add_argument("--lying", action="store_true", help="Preview the prone pose for Kujira")
    parser.add_argument("--zoom", type=float, default=1, choices=(1, 1.25))
    parser.add_argument("--empty", action="store_true")
    parser.add_argument("--timeout", type=int, default=900, help="Close this test window after N seconds")
    parser.add_argument("--capture-dir", type=Path, help="Use agent-desktop to verify, capture and close this demo")
    args = parser.parse_args()
    os.environ["ASTRA_OFFLINE"] = "1"
    mimetypes.add_type("text/javascript", ".mjs")
    ui = Path(__file__).resolve().parents[1] / "ui"
    with TemporaryDirectory(prefix="astra-qa-webview-", ignore_cleanup_errors=True) as profile, \
            ThreadingHTTPServer(("127.0.0.1", 0), partial(Assets, directory=str(ui))) as server:
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = profile
        Thread(target=server.serve_forever, daemon=True).start()
        page = "flow_editor.html?flow=flow_work_mode" if args.page == "editor" else f"dashboard.html?tab={args.page}"
        url = f"http://127.0.0.1:{server.server_port}/dashboard/{page}"
        window = webview.create_window(TITLE, url, js_api=DemoBridge(args.empty, args.long),
                                       width=args.width, height=args.height, min_size=(420, 420),
                                       focus=False, frameless=True, easy_drag=True, background_color="#13141b")
        done = Event()
        window.events.closed += done.set
        errors = []

        def inspect_or_wait():
            try:
                if not window.events.loaded.wait(20):
                    raise RuntimeError("Истекло время загрузки тестовой страницы.")
                window.resize(args.width, args.height)
                if args.zoom != 1:
                    from System import Action

                    def apply_zoom():
                        window.native.browser.webview.ZoomFactor = args.zoom

                    window.native.Invoke(Action(apply_zoom))
                if args.page == "model":
                    window.evaluate_js("""document.querySelector('[data-tab="model"]').click();true""")
                if args.inspector and args.page == "editor":
                    window.evaluate_js("""document.querySelector('.palette-item[data-node-key=time_range]').click();true""")
                if args.page == "workshop" and not args.empty:
                    # Only this process's loopback page and temporary WebView2 profile.
                    window.evaluate_js("""
                        (async () => {
                          const {openPreset} = await import('./flow_graph.mjs');
                          const {storeFlow} = await import('./flow_store.mjs');
                          const demo = [['scenario_morning', 'Утро'], ['flow_work_mode', 'Работа'],
                                        ['flow_guard', 'Вечерний отчёт']];
                          for (const [key, name] of demo) storeFlow({...openPreset(key), name});
                          window.dispatchEvent(new StorageEvent('storage', {key: 'astra_flows_v1'}));
                        })()
                    """)
                if args.capture_dir:
                    if args.page == "model":
                        for _ in range(50):
                            if window.evaluate_js("!!document.querySelector('.model-preview[data-seat=window] canvas.kujira')"):
                                break
                            time.sleep(.1)
                        else:
                            raise TimeoutError("Персонаж не загрузился")
                        if args.taskbar or args.lying:
                            support = "taskbar" if args.taskbar else "window"
                            mode = support + ("_lie" if args.lying else "_sit")
                            pose = "lying" if args.lying else "sitting"
                            window.evaluate_js(f"""
                                const mode = document.getElementById('avatar-anchor');
                                mode.value = '{mode}';
                                mode.dispatchEvent(new Event('change', {{bubbles: true}}));
                                true
                            """)
                            if not window.evaluate_js(
                                    f"!!document.querySelector('.model-preview[data-seat={support}][data-pose={pose}]')"):
                                raise AssertionError(f"Не удалось выбрать положение {mode}")
                    time.sleep(.55)
                    if args.zoom > 1:
                        for _ in range(35):
                            if window.evaluate_js("window.devicePixelRatio") >= args.zoom:
                                break
                            time.sleep(.08)
                        else:
                            raise TimeoutError("WebView2 не подтвердил изменение масштаба")
                    print("CSS", window.evaluate_js("[innerWidth,innerHeight,devicePixelRatio]"), flush=True)
                    capture_test_window(args, profile)
                else:
                    done.wait(args.timeout)
            except Exception as error:
                errors.append(error)
            finally:
                if not done.is_set():
                    window.destroy()

        try:
            webview.start(inspect_or_wait, gui="edgechromium", private_mode=True, storage_path=profile)
            if errors:
                raise errors[0]
        finally:
            done.set()
            server.shutdown()


if __name__ == "__main__":
    main()
