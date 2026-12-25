"""Independent QA audit tests for Astra cold-start -> first command -> panel reply path.

Scope:
- Cold-start readiness of the three WebView2 surfaces (avatar, hidden dashboard, floating bar)
- Keyless operation (provider='none', offline and online-without-key)
- Voice addressing by configured wake_name and default microphone state
- Unified button/state recovery after cancellation across dashboard, bar, and avatar
- Explicit consent boundary before frames or window OCR reach a model, permission reset,
  and non-transferability across provider/model switches
- Bundle completeness in AstraStandalone.spec and scripts/check_pc_bundle.py

Isolation invariants:
- Loopback-only sys.addaudithook blocks all non-loopback network/DNS calls.
- Uses only temporary profiles (tmp_path), fake desktops, fake cores, and fake models.
- Never touches real desktop input, microphone, personal keys/settings/messages, or dist/.
"""
from __future__ import annotations

import ast
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
import urllib.parse
import urllib.request

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import (
    attachments,
    bridge as bridge_mod,
    cloud_ai,
    config as config_mod,
    overlay as overlay_mod,
    pc_control,
    pipeline as pipeline_mod,
    runtime as runtime_mod,
    ui_server,
    window_manager as wm_mod,
)
from astra_assistant.app.assistant_services import DEFAULT, AssistantServices
from astra_assistant.app.command_bar import CommandBar
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.pc_commands import ControlError
from astra_assistant.app.pipeline import Pipeline
from astra_assistant.app.runtime import Runtime
from astra_assistant.app.window_manager import WindowManager

# ---------------------------------------------------------------------------
# Strict loopback-only audit hook (no external network or DNS)
# ---------------------------------------------------------------------------
_ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False
_AUDIT_ENABLED = False


def _loopback_audit_hook(event: str, args: tuple) -> None:
    if not _AUDIT_ENABLED:
        return
    if event in ("socket.connect", "socket.sendto", "socket.bind"):
        addr = args[1]
        host = addr[0] if isinstance(addr, tuple) and addr else addr
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback {event} -> {host!r}")
    elif event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback DNS lookup -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _enforce_loopback_only():
    global _AUDIT_INSTALLED, _AUDIT_ENABLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_audit_hook)
        _AUDIT_INSTALLED = True
    _AUDIT_ENABLED = True
    try:
        yield
    finally:
        _AUDIT_ENABLED = False


# ---------------------------------------------------------------------------
# Reusable synthetic fakes (zero real desktop/mic/network/personal state)
# ---------------------------------------------------------------------------
class FakeDesktop:
    def __init__(self, *, rows=None, active=20):
        self.rows = list(rows) if rows is not None else [
            dict(id=90, pid=1, title="Работа — Edge", app="msedge.exe"),
            dict(id=20, pid=2, title="Заметки — Блокнот", app="notepad.exe"),
        ]
        self.active = active
        self.independent = None
        self.events = []
        self.captures = 0
        self.selection_reads = 0
        self.selection_text = ""
        self.image = Image.new("RGB", (800, 600), "white")
        self.guarded = False

    def foreground(self):
        return self.active

    def prepare_live(self, previous, cancel):
        if cancel.is_set():
            raise InterruptedError
        return previous[0] if previous else self.active

    def windows(self, *, only=None):
        return [dict(r) for r in self.rows if only is None or r["id"] == only]

    @contextmanager
    def watch(self, cancel):
        assert not self.guarded
        self.guarded = True
        try:
            yield
        finally:
            self.guarded = False

    def use_independent_input(self, ids):
        self.independent = tuple(ids)
        self.events.append(("use_independent", tuple(ids)))

    def begin_task(self, ids, cancel):
        if cancel.is_set():
            raise InterruptedError
        self.events.append(("begin_task", tuple(ids)))
        self.focus(ids[0], cancel)

    def switch(self, src, dest, cancel):
        if cancel.is_set():
            raise InterruptedError
        self.events.append(("switch", src, dest))
        self.focus(dest, cancel)

    def check(self, hwnd, cancel):
        if cancel.is_set():
            raise InterruptedError
        if not self.independent and hwnd != self.active:
            raise ControlError("Окно изменилось.")

    def focus(self, hwnd, cancel, *, source=None):
        if cancel.is_set():
            raise InterruptedError
        self.events.append(("focus", hwnd))
        if not self.independent:
            self.active = hwnd

    def field(self, hwnd):
        return 101

    def area(self, hwnd):
        return (100, 100, 800, 600)

    def capture(self, hwnd, cancel):
        self.check(hwnd, cancel)
        self.captures += 1
        return self.image.copy(), self.area(hwnd)

    def selected_text(self, hwnd, cancel):
        self.check(hwnd, cancel)
        self.selection_reads += 1
        return self.selection_text

    def perform(self, action, hwnd, area, cancel):
        self.check(hwnd, cancel)
        self.events.append(("perform", hwnd, action))


class FakeCore:
    API_VERSION = 1

    def __init__(self):
        self.published: list[dict] = []
        self.running = False
        self.start_calls = 0
        self.stop_calls = 0
        self.volume = 50
        self.muted = False
        self.playback_epoch = 0
        self.cancelled_epochs: list[int] = []

    def publish(self, raw: str) -> None:
        self.published.append(json.loads(raw))

    def capture_running(self) -> bool:
        return self.running

    def start_audio_capture(self) -> bool:
        self.start_calls += 1
        self.running = True
        return True

    def stop_audio_capture(self) -> None:
        self.stop_calls += 1
        self.running = False

    def audio_error(self) -> str:
        return ""

    def audio_inputs(self):
        return (["Synthetic Mic 1", "Synthetic Mic 2"], "Synthetic Mic 1")

    def active_input(self) -> str:
        return "Synthetic Mic 1" if self.running else ""

    def set_speech_pause(self, ms: int) -> None:
        self.pause_ms = ms

    def begin_playback(self) -> int:
        self.playback_epoch += 1
        return self.playback_epoch

    def write_pcm(self, epoch: int, pcm: bytes, rate: int) -> bool:
        return epoch not in self.cancelled_epochs

    def cancel_playback(self, epoch: int) -> bool:
        self.cancelled_epochs.append(epoch)
        return True

    def get_volume(self) -> int:
        return self.volume

    def set_volume(self, pct: int) -> None:
        self.volume = pct

    def get_mute(self) -> bool:
        return self.muted

    def set_mute(self, muted: bool) -> None:
        self.muted = muted


class FakeTTS:
    cache: dict = {}

    async def synthesize_stream(self, text: str, mood: str, voice: str):
        yield PcmChunk(b"\x00\x00" * 320, 16000)


class FakeMemory:
    async def search(self, query, scope, limit=5):
        return []

    async def facts(self, query, scope, limit=5):
        return []

    async def add_turn(self, chat_id, scope, text, answer):
        pass

    async def add(self, text, scope):
        pass


class FakeOverlay:
    def __init__(self):
        self.last_external = (20, 42, 72)
        self.running = True
        self.scheduled = 0

    def _schedule(self):
        self.scheduled += 1
        return True

    def make_room(self, points, cancel):
        return None


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.delenv("ASTRA_OFFLINE", raising=False)
    monkeypatch.setattr(config_mod, "USER_CONFIG_FILE", tmp_path / "config.json")
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(svc.profile, volume=0))
    driver = FakeDesktop()
    svc.pc.driver_factory = lambda: driver
    core = FakeCore()
    pipe = Pipeline(core, None, FakeTTS(), svc, FakeMemory(), fast_path=svc.action, services=svc)
    pipe.avatar_controls = True

    manager = SimpleNamespace(
        avatar_win=None,
        dashboard_win=None,
        overlay=FakeOverlay(),
        _dashboard_visible=False,
        is_window_visible=lambda name: manager._dashboard_visible if name == "dashboard" else True,
        show_window=Mock(),
        command_bar=None,
    )
    api = bridge_mod.AstraBridge(window_manager=manager)
    rt = SimpleNamespace(
        services=svc,
        pipeline=pipe,
        core=core,
        native=core,
        capture_lock=threading.RLock(),
        capture_error="",
        stop_pc=Mock(side_effect=svc.pc.stop),
        cancel_dialogue=Mock(side_effect=svc.pc.stop),
        capture=lambda enabled, microphone=None: (
            core.start_audio_capture() if enabled else (core.stop_audio_capture() or True)
        ),
        submit=Mock(return_value={"queued": True, "id": "stub"}),
    )
    api._runtime = rt
    bar = CommandBar(manager, api)
    bar._hwnd = 999
    bar._ready = True
    bar._can_prompt = lambda: bool(bar._id and bar._visible and not bar._closing)
    manager.command_bar = bar
    bar._bind(rt)

    calls: list[dict] = []
    replies: list[list[str]] = []

    async def fake_stream(provider, model, key, messages, **options):
        calls.append(dict(provider=provider, model=model, messages=messages, options=options))
        tokens = replies.pop(0) if replies else ['{"action":"done","text":"Ок"}']
        for tok in tokens:
            yield tok

    svc.cloud._stream_fn = fake_stream
    monkeypatch.setattr(cloud_ai, "stream", fake_stream)

    def configure_cloud(provider="openai", model="gpt-4o"):
        svc.keys.require = lambda p: f"fake-{p}-key"
        svc.keys.status = lambda: {p: (p == provider) for p in (*("openai", "deepseek", "openrouter", "xai", "anthropic", "gemini", "qwen"), "brave")}
        svc.save(profile=dict(svc.profile, provider=provider, model=model))

    async def run_turn(text: str, *, spoken: bool = False, turn_id: str | None = None):
        tid = turn_id or f"turn_{len(core.published) + 1:04d}"
        if spoken:
            core.running = True
        await pipe.run(
            tid,
            core.begin_playback(),
            text=text,
            recognized_ms=0 if spoken else None,
            mode="chat",
            voice="xenia",
        )
        done = [e for e in core.published if e.get("id") == tid and e.get("type") in ("chat.done", "error")]
        return done[-1] if done else None

    return SimpleNamespace(
        tmp_path=tmp_path,
        svc=svc,
        driver=driver,
        core=core,
        pipe=pipe,
        manager=manager,
        api=api,
        rt=rt,
        bar=bar,
        calls=calls,
        replies=replies,
        configure_cloud=configure_cloud,
        run_turn=run_turn,
    )


# ===========================================================================
# 1. Cold-start readiness of the three WebView2 surfaces
# ===========================================================================
def test_ui_server_serves_three_webview_pages_and_kujira_concurrently():
    """Concurrent cold-start asset burst from avatar, dashboard, and bar succeeds on 127.0.0.1."""
    address, common_path, server = ui_server.AstraUIServer.start_server([], 0)
    try:
        assert address.startswith("http://127.0.0.1:")
        assert address.endswith("/" + ui_server.UI_PREFIX)
        assert Path(common_path) == config_mod.UI_DIR.resolve()

        paths = [
            ("avatar/avatar.html", "text/html", True),
            ("avatar/avatar.js", "text/javascript", True),
            ("avatar/pc_bar.mjs", "text/javascript", True),
            ("avatar/livliv_viewer.mjs", "text/javascript", True),
            ("avatar/assets/characters/p01/model.json", "application/json", True),
            ("dashboard/dashboard.html", "text/html", True),
            ("dashboard/dashboard.js", "text/javascript", True),
            ("dashboard/pc_control.mjs", "text/javascript", True),
            ("dashboard/bar.html", "text/html", True),
            ("dashboard/bar.mjs", "text/javascript", True),
            ("dashboard/bar.css", "text/css", True),
            ("shared/ws_client.mjs", "text/javascript", True),
            ("assets/command-star.svg", "image/svg+xml", False),
        ]

        def fetch(item):
            rel, expected_mime, expect_no_store = item
            with urllib.request.urlopen(address + rel, timeout=5) as resp:
                body = resp.read()
                return rel, resp.status, resp.headers.get("Content-Type", ""), resp.headers.get("Cache-Control", ""), len(body), expected_mime, expect_no_store

        # Fire 3x concurrent burst (39 requests) to simulate three cold WebView2 windows
        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(fetch, paths * 3))

        for rel, status, ctype, cache_ctl, size, expected_mime, expect_no_store in results:
            assert status == 200, rel
            assert size > 0, rel
            assert ctype.startswith(expected_mime), (rel, ctype)
            if expect_no_store:
                assert cache_ctl == "no-store", (rel, cache_ctl)

        # Legacy unprefixed URL must remain 404 to prevent stale WebView2 cache reuse
        legacy_url = f"http://127.0.0.1:{server.port}/dashboard/dashboard.html"
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(legacy_url, timeout=5)
        assert exc.value.code == 404
    finally:
        server.httpd.shutdown()
        server.httpd.server_close()


def test_window_manager_compact_creates_three_isolated_windows(monkeypatch):
    """compact=True creates avatar, hidden dashboard, and floating bar without exposing WS config to bar."""
    created = []

    class FakeEvent:
        def __iadd__(self, fn):
            return self

    class FakeWin:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.events = SimpleNamespace(before_show=FakeEvent(), loaded=FakeEvent(), closed=FakeEvent(), shown=FakeEvent())

    fake_webview = SimpleNamespace(
        settings={},
        create_window=lambda **kw: (created.append(kw), FakeWin(**kw))[1],
    )
    monkeypatch.setattr(wm_mod, "HAS_WEBVIEW", True)
    monkeypatch.setattr(wm_mod, "webview", fake_webview)
    monkeypatch.setattr(overlay_mod, "configure_webview_composition", lambda: None)

    wm = WindowManager()
    wm.overlay.remember_foreground = lambda: None
    api = bridge_mod.AstraBridge(window_manager=wm)
    avatar, dashboard = wm.create_windows(js_api=api, compact=True)
    try:
        assert len(created) == 3
        av_kw, dash_kw, bar_kw = created
        assert av_kw["hidden"] is False and av_kw["transparent"] is True and av_kw["focus"] is False
        assert dash_kw["hidden"] is True and dash_kw["js_api"] is api
        assert bar_kw["url"].endswith("bar.html")
        assert bar_kw["js_api"] is wm.command_bar
        assert not hasattr(wm.command_bar, "get_ws_config")
        assert not hasattr(wm.command_bar, "pc_preview")
        assert wm.is_window_visible("dashboard") is False
    finally:
        if wm.command_bar:
            wm.command_bar._shutdown()


def test_defect_window_manager_bar_url_unresolved_breaks_under_symlink_or_short_path(tmp_path, monkeypatch):
    """If UI_DIR has an unresolved alias/junction (e.g. Windows 8.3 _MEIPASS), bar.html resolves outside astra-ui/ -> 404."""
    real_ui = tmp_path / "real_target" / "ui"
    (real_ui / "dashboard").mkdir(parents=True)
    (real_ui / "avatar").mkdir(parents=True)
    (real_ui / "dashboard" / "dashboard.html").write_text("<html>dash</html>", encoding="utf-8")
    (real_ui / "dashboard" / "bar.html").write_text("<html>bar</html>", encoding="utf-8")
    (real_ui / "avatar" / "avatar.html").write_text("<html>avatar</html>", encoding="utf-8")

    # Create a junction/symlink alias to simulate Windows 8.3 short path or junctioned install dir
    alias_root = tmp_path / "alias_mount"
    if os.name == "nt":
        import subprocess
        subprocess.run(["cmd", "/c", "mklink", "/J", str(alias_root), str(tmp_path / "real_target")],
                       check=True, capture_output=True)
    else:
        alias_root.symlink_to(tmp_path / "real_target")

    alias_ui = alias_root / "ui"
    created = []

    class FakeEvent:
        def __iadd__(self, fn):
            return self

    class FakeWin:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.events = SimpleNamespace(before_show=FakeEvent(), loaded=FakeEvent(), closed=FakeEvent(), shown=FakeEvent())

    fake_webview = SimpleNamespace(
        settings={},
        create_window=lambda **kw: (created.append(kw), FakeWin(**kw))[1],
    )
    monkeypatch.setattr(wm_mod, "HAS_WEBVIEW", True)
    monkeypatch.setattr(wm_mod, "webview", fake_webview)
    monkeypatch.setattr(wm_mod, "AVATAR_HTML", alias_ui / "avatar" / "avatar.html")
    monkeypatch.setattr(wm_mod, "DASHBOARD_HTML", alias_ui / "dashboard" / "dashboard.html")
    monkeypatch.setattr(overlay_mod, "configure_webview_composition", lambda: None)

    wm = WindowManager()
    wm.overlay.remember_foreground = lambda: None
    wm.create_windows(js_api=object(), compact=True)
    try:
        common_path = str(alias_ui.resolve())
        prefix = "http://127.0.0.1:42001/astra-ui/"
        # Mirror pywebview.window.Window._resolve_url()
        for kw in created:
            rel = os.path.relpath(kw["url"], common_path)
            resolved = urllib.parse.urljoin(prefix, rel.replace("\\", "/"))
            assert resolved.startswith(prefix), f"Escaped prefix: {kw['url']} -> {resolved}"
    finally:
        if wm.command_bar:
            wm.command_bar._shutdown()


def test_defect_overlay_emit_ui_state_blocks_on_unready_dashboard():
    """On cold start, avatar loads before hidden dashboard; _emit_ui_state must not call evaluate_js on unready dashboard."""
    unready_event = threading.Event()  # Never set (simulates hidden dashboard still booting)
    called_unready = []

    class UnreadyWindow:
        def __init__(self):
            self.events = SimpleNamespace(_pywebviewready=unready_event)

        def evaluate_js(self, script: str):
            called_unready.append(script)
            # pywebview @_pywebview_ready_call blocks on _pywebviewready.wait(20)
            unready_event.wait(0.25)

    ready_calls = []

    class ReadyWindow:
        def __init__(self):
            self.events = SimpleNamespace(_pywebviewready=threading.Event())
            self.events._pywebviewready.set()

        def evaluate_js(self, script: str):
            ready_calls.append(script)

    mgr = SimpleNamespace(avatar_win=ReadyWindow(), dashboard_win=UnreadyWindow(), command_bar=None)
    ov = overlay_mod.DesktopOverlay(mgr)
    t0 = time.monotonic()
    ov._emit_ui_state()
    elapsed = time.monotonic() - t0
    assert ready_calls, "Ready avatar window must receive overlay state"
    assert not called_unready and elapsed < 0.1, (
        f"_emit_ui_state called evaluate_js on unready dashboard_win and stalled {elapsed:.3f}s"
    )


def test_defect_command_bar_reports_ready_before_dashboard_ws_ready(harness):
    """If dashboard WS is not yet ready (astraPCStart returns False), bar should not claim ready=True and fail first submit."""
    harness.api.dashboard_win = Mock()
    harness.api.dashboard_win.evaluate_js.return_value = False  # stream.state !== 'ready'
    state = harness.bar.state()
    if state["ready"]:
        res = harness.bar.submit("Напечатай «Тест»")
        assert res.get("queued") is True, f"Bar reported ready=True but first command failed: {res!r}"


def test_defect_ui_server_stderr_none_on_error_in_windowless_exe(monkeypatch):
    """In PyInstaller console=False / pythonw.exe, sys.stderr is None; WSGIRequestHandler must not crash on log_message/get_stderr."""
    monkeypatch.setattr(sys, "stderr", None)
    address, _, server = ui_server.AstraUIServer.start_server([], 0)
    errors = []
    orig_handle_error = server.httpd.handle_error

    def capture_error(request, client_address):
        errors.append(sys.exc_info()[1])

    server.httpd.handle_error = capture_error
    try:
        # Send malformed HTTP request line -> triggers BaseHTTPRequestHandler.send_error -> log_error -> log_message -> sys.stderr.write
        with socket.create_connection(("127.0.0.1", server.port), timeout=3) as sock:
            sock.sendall(b"BADREQUEST\r\n\r\n")
            sock.recv(1024)
        time.sleep(0.05)
        assert not errors, f"Handler crashed when sys.stderr is None: {errors!r}"
    finally:
        server.httpd.handle_error = orig_handle_error
        server.httpd.shutdown()
        server.httpd.server_close()


# ===========================================================================
# 2. Keyless operation (provider='none', fresh profile)
# ===========================================================================
def test_keyless_local_pc_commands_and_read_only_work_without_api_key(harness, monkeypatch):
    """With provider='none' and zero keys, local PC commands and local window inspection work with zero cloud calls."""
    assert harness.svc.profile["provider"] == "none"
    assert harness.bar.state()["model"] == ""
    assert harness.bar.state()["cloud"] is False

    # 1. Direct typing command
    done = asyncio.run(harness.run_turn("Напечатай «Проверка без ключа»"))
    assert done["type"] == "chat.done" and done["text"] == "Готово."
    assert harness.driver.events[-1] == ("perform", 20, {"action": "type", "text": "Проверка без ключа"})
    assert not harness.calls

    # 2. Read-only window inspection uses local selection / OCR + NanoDet without any API key
    harness.driver.selection_text = "Синтетический выделенный текст"
    done_read = asyncio.run(harness.run_turn("Посмотри"))
    assert done_read["type"] == "chat.done"
    assert "Синтетический выделенный текст" in done_read["text"]
    assert not harness.calls

    # 3. Free-form cloud PC task returns friendly keyless guidance (no crash, no cloud calls)
    done_cloud = asyncio.run(harness.run_turn("ПК, перекрась таблицу в зелёный"))
    assert done_cloud["type"] == "chat.done"
    assert "ключ" in done_cloud["text"].lower() or "модель" in done_cloud["text"].lower()
    assert not harness.calls

    # 4. Ordinary chat without a key returns friendly error without crashing
    done_chat = asyncio.run(harness.run_turn("Привет, расскажи про космос"))
    assert done_chat["type"] == "error"
    assert "ключ" in done_chat["message"].lower() or "модель" in done_chat["message"].lower()
    assert not harness.calls


def test_defect_command_bar_keyless_builtin_commands_misrouted(harness):
    """Built-in keyless commands entered into the bar must not ask for an API key or trigger window OCR."""
    harness.api.dashboard_win = Mock()
    harness.api.dashboard_win.evaluate_js.return_value = True
    submitted = []
    harness.rt.submit = lambda cmd, turn_id=None: submitted.append((cmd, turn_id)) or {"queued": True, "id": turn_id}

    res = harness.bar.submit("Покажи команды ПК")
    assert res == {"queued": True}
    cmd, tid = submitted[-1]
    done = asyncio.run(harness.run_turn(cmd, turn_id=tid))
    assert "ключ" not in done["text"].lower(), f"Expected local PC help, got keyless refusal: {done['text']!r}"


# ===========================================================================
# 3. Default microphone state & voice addressing by selected wake_name
# ===========================================================================
def test_default_microphone_is_off_at_cold_start(tmp_path, monkeypatch):
    """Cold start must keep microphone OFF everywhere and never invoke start_audio_capture."""
    monkeypatch.setattr(config_mod, "USER_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "memory.db"))

    core = FakeCore()
    core.start_hub = lambda token: "ws://127.0.0.1:1/v1"
    stop_evt = threading.Event()

    def read_event():
        stop_evt.wait(5)
        return (json.dumps({"type": "shutdown"}), b"")

    core.read_event = read_event
    core.stop_hub = stop_evt.set

    manager = SimpleNamespace(avatar_win=None, dashboard_win=None, overlay=FakeOverlay(), command_bar=None)
    api = bridge_mod.AstraBridge(window_manager=manager)
    rt = Runtime(core, lambda *_: None)
    bar = CommandBar(manager, api)
    manager.command_bar = bar
    bar._bind(rt)
    api._runtime = rt
    rt.start()
    try:
        assert core.start_calls == 0
        assert core.capture_running() is False
        assert api.get_offline_stt_state()["running"] is False
        assert api.get_avatar_pc_state()["mic"] is False
        assert api.get_audio_input_state()["running"] is False
        assert bar.state()["mic"] is False
    finally:
        rt.close()


def test_voice_addressing_honors_custom_wake_name_and_rejects_bare_commands(harness):
    """With wake_name='Нова', voice PC commands work only with 'Нова' and are rejected without a name."""
    harness.svc.save(profile=dict(harness.svc.profile, wake_name="Нова"))
    assert harness.bar.state()["wake"] == "Нова"

    # Bare PC/live commands must be rejected by voice
    for bare in ("Нажми Enter", "В Блокноте напиши тест", "Открой Блокнот и напиши план", "Посмотри"):
        assert harness.svc.accepts_speech(bare) is False, bare
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(harness.run_turn(bare, spoken=True))
    assert not harness.driver.events

    # Commands addressed to selected name 'Нова' must succeed
    done = asyncio.run(harness.run_turn("Нова, в Блокноте напиши Привет", spoken=True))
    assert done["type"] == "chat.done" and done["text"] == "Готово."
    assert harness.driver.events[-1] == ("perform", 20, {"action": "type", "text": "Привет"})


@pytest.mark.parametrize("utterance", [
    "Астра, в Блокноте напиши секретный план",
    "Астра, открой Блокнот и напиши отчёт",
    "Астра, напиши сюда тестовый пароль",
    "Астра, покажи где кнопка Поиск",
    "Сири, в Блокноте напиши тест",
])
def test_defect_wrong_wake_name_with_live_natural_request_leaks_to_cloud_chat(harness, utterance):
    """When wake_name='Нова' and live PC bar is active, a live PC command addressed to another name must be rejected, never sent to cloud chat."""
    harness.configure_cloud("openai", "gpt-4o")
    harness.svc.save(profile=dict(harness.svc.profile, wake_name="Нова", wake_only=False))
    harness.replies.append(["Утечка в облачный чат!"])

    assert harness.svc.accepts_speech(utterance) is False
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(harness.run_turn(utterance, spoken=True))
    assert not harness.calls, f"Utterance {utterance!r} leaked to cloud LLM!"


def test_defect_runtime_wake_only_rejection_omits_wake_name(harness):
    """In wake_only=True mode, rejecting unaddressed speech must include wake_name so Dashboard shows 'Для команды скажите «Нова, …»'."""
    harness.svc.save(profile=dict(harness.svc.profile, wake_name="Нова", wake_only=True))
    harness.core.running = True
    fake_rt = Runtime.__new__(Runtime)
    fake_rt.services = harness.svc
    fake_rt.core = harness.core
    fake_rt.pipeline = harness.pipe
    fake_rt._listening_generation = 1
    fake_rt.local = SimpleNamespace(transcribe=lambda pcm, rate: asyncio.sleep(0, result="привет без имени"))

    asyncio.run(fake_rt._recognize_address({"thread_id": harness.svc.thread_id}, b"\x00" * 3200, 1))
    mic_events = [e for e in harness.core.published if e.get("type") == "mic.state" and e.get("message") == "Жду обращения по имени"]
    assert mic_events, "Expected rejection mic.state event"
    assert mic_events[-1].get("wake_name") == "Нова"


# ===========================================================================
# 4. Unified button / cancel state across all surfaces
# ===========================================================================
@pytest.mark.parametrize("cancel_via", ["bar_stop", "bar_deny", "dashboard_stop_pc", "dashboard_deny"])
def test_cancel_during_consent_resets_bar_pc_and_avatar_consistently(harness, cancel_via):
    """Cancelling from any surface while waiting for model consent leaves bar, pc, and avatar cleanly idle."""
    harness.configure_cloud("openai", "gpt-4o")
    if cancel_via == "dashboard_deny":
        harness.manager._dashboard_visible = True
        harness.svc.pc.show_review = Mock()

    async def exercise():
        task = asyncio.create_task(harness.run_turn("Что видишь в окне?", turn_id="t_cancel_1"))
        async with asyncio.timeout(1.5):
            while not (harness.bar._permission or harness.svc.pc._pending) and not task.done():
                await asyncio.sleep(0.005)
        assert harness.svc.pc.active
        if cancel_via == "bar_stop":
            assert harness.bar.state()["active"] is True
            assert harness.bar.state()["permission"] is not None
            assert harness.bar.stop() is True
        elif cancel_via == "bar_deny":
            rev = harness.bar.state()["permission"]["revision"]
            assert harness.bar.resolve_permission(rev, "deny") is True
        elif cancel_via == "dashboard_stop_pc":
            assert harness.api.stop_pc_control() is True
        elif cancel_via == "dashboard_deny":
            token = harness.svc.pc._pending.token
            assert harness.api.resolve_pc_review(token, None) is True
        return await task

    done = asyncio.run(exercise())
    assert done["type"] == "chat.done"
    assert done["text"] == pc_control.STOPPED
    assert harness.svc.pc.active is False
    assert harness.bar.state()["active"] is False
    assert harness.bar.state()["permission"] is None
    assert harness.bar._expanded is False
    assert harness.svc.pc_cloud is False
    assert harness.driver.captures == 0
    assert harness.calls == []
    avatar_controls = [e["controls"] for e in harness.core.published if e.get("type") == "avatar.overlay" and "controls" in e]
    assert avatar_controls and avatar_controls[-1].get("active") is False


def test_defect_dashboard_stop_during_command_bar_submit_race(harness):
    """If Dashboard clicks Stop (stop_pc_control -> rt.stop_pc) during evaluate_js, CommandBar.submit must NOT queue the cancelled task."""
    real_rt = Runtime.__new__(Runtime)
    real_rt.services = harness.svc
    real_rt.core = harness.core
    real_rt.pipeline = harness.pipe
    real_rt._pc_stop_state = Runtime._new_pc_state()
    real_rt._closing = threading.Event()
    queued = []

    def fake_submit(text, **kwargs):
        queued.append((text, kwargs))
        return {"queued": True, "id": kwargs.get("turn_id")}

    real_rt.submit = fake_submit
    harness.api._runtime = real_rt
    harness.api.dashboard_win = Mock()

    def simulate_dashboard_stop_during_register(script):
        # Dashboard registered turn and user immediately hit Dashboard #btn-stop-chat -> stop_pc_control()
        harness.api.stop_pc_control()
        return True

    harness.api.dashboard_win.evaluate_js.side_effect = simulate_dashboard_stop_during_register
    harness.bar.submit("Напечатай «Отменено»")
    assert not queued, f"Cancelled command was still queued after Dashboard stop_pc_control(): {queued!r}"


def test_defect_forget_api_key_does_not_signal_command_bar(harness):
    """Deleting the active provider key must notify CommandBar so it clears the old model and 'Сбросить доступ' button."""
    harness.configure_cloud("openai", "gpt-4o")
    harness.svc.save(pc_cloud=True)
    assert harness.bar.state()["cloud"] is True
    assert harness.bar.state()["model"] == "gpt-4o"

    # Mock DPAPI key storage change to avoid touching real Windows DPAPI
    harness.svc.keys.change = lambda provider, enabled, key, forget: {p: False for p in (*("openai", "deepseek", "openrouter", "xai", "anthropic", "gemini", "qwen"), "brave")}
    version_before = harness.bar._version
    harness.bar._changed.clear()

    res = harness.api.set_ai_key("openai", "", forget=True)
    assert res.get("reset") is True
    assert harness.svc.pc_cloud is False
    assert harness.bar._version > version_before and harness.bar._changed.is_set(), (
        "CommandBar was never signalled after active API key deletion!"
    )


# ===========================================================================
# 5. Privacy & consent boundary: no frames/OCR before consent, reset, no transfer
# ===========================================================================
@pytest.mark.parametrize("provider,model,uses_ocr", [
    ("openai", "gpt-4o", False),
    ("deepseek", "deepseek-chat", True),
    ("deepseek", "deepseek-flash", False),
])
def test_no_frames_or_ocr_sent_before_explicit_consent(harness, monkeypatch, provider, model, uses_ocr):
    """Before explicit consent, neither frames nor window OCR reach the model; deny sends nothing; once is single-use."""
    harness.configure_cloud(provider, model)
    assert cloud_ai.pc_uses_ocr(provider, model) is uses_ocr

    ocr_calls = []

    async def fake_ocr(image, *, positions=False, label=None):
        ocr_calls.append((positions, label))
        return [["СекретныйТекст", 120, 80]] if positions else "СекретныйТекст"

    monkeypatch.setattr(attachments, "_ocr", fake_ocr)
    harness.replies.extend([
        ['{"action":"done","text":"Прочитано 1"}'],
        ['{"action":"done","text":"Прочитано 2"}'],
    ])

    # Step 1: Deny -> zero captures, zero OCR, zero selection reads, zero model calls, pc_cloud remains False
    async def run_with_choice(choice: str, tid: str):
        captures_before = harness.driver.captures
        ocr_before = len(ocr_calls)
        sel_before = harness.driver.selection_reads
        calls_before = len(harness.calls)
        task = asyncio.create_task(harness.run_turn("Что видишь в окне?", turn_id=tid))
        async with asyncio.timeout(1.5):
            while not harness.bar._permission and not task.done():
                await asyncio.sleep(0.005)
        # Critical invariant: while waiting for consent, nothing was observed or sent
        assert harness.driver.captures == captures_before
        assert len(ocr_calls) == ocr_before
        assert harness.driver.selection_reads == sel_before
        assert len(harness.calls) == calls_before
        rev = harness.bar.state()["permission"]["revision"]
        assert harness.bar.resolve_permission(rev, choice) is True
        return await task

    res_deny = asyncio.run(run_with_choice("deny", "t_deny"))
    assert res_deny["text"] == pc_control.STOPPED
    assert harness.driver.captures == 0
    assert ocr_calls == []
    assert harness.calls == []
    assert harness.svc.pc_cloud is False

    # Step 2: Approve ONCE -> model receives frame (vision) or OCR (deepseek-chat), pc_cloud stays False
    res_once = asyncio.run(run_with_choice("once", "t_once"))
    assert res_once["text"] == "Прочитано 1"
    assert len(harness.calls) == 1
    user_msg = harness.calls[0]["messages"][-1]
    if uses_ocr:
        assert "images" not in user_msg
        assert "СекретныйТекст" in user_msg["content"]
    else:
        assert user_msg.get("images") and user_msg["images"][0].startswith(b"\xff\xd8")
    assert harness.svc.pc_cloud is False

    # Step 3: Next task STILL prompts (no silent carryover from 'once') and approves with 'remember'
    res_remember = asyncio.run(run_with_choice("remember", "t_rem"))
    assert res_remember["text"] == "Прочитано 2"
    assert harness.svc.pc_cloud is True
    saved_disk = json.loads((harness.tmp_path / "desktop.json").read_text("utf-8"))
    assert saved_disk["pc_cloud"] == [provider, model]


def test_saved_permission_can_be_reset_and_never_transfers_to_other_provider_or_model(harness, monkeypatch):
    """Saved pc_cloud can be reset and is strictly bound to (provider, model) in memory and across restarts."""
    harness.configure_cloud("openai", "gpt-4o")
    harness.svc.save(pc_cloud=True)
    assert harness.svc.pc_cloud is True
    assert AssistantServices(root=harness.tmp_path).pc_cloud is True

    # 1. Reset via CommandBar.forget_model() -> revoked in memory AND on disk -> next call prompts again
    assert harness.bar.forget_model() is True
    assert harness.svc.pc_cloud is False
    assert harness.bar.state()["cloud"] is False
    assert AssistantServices(root=harness.tmp_path).pc_cloud is False

    async def verify_prompted(tid: str):
        task = asyncio.create_task(harness.run_turn("Что видишь в окне?", turn_id=tid))
        async with asyncio.timeout(1.5):
            while not harness.bar._permission and not task.done():
                await asyncio.sleep(0.005)
        assert harness.bar._permission is not None
        assert harness.driver.captures == 0 and harness.calls == []
        rev = harness.bar.state()["permission"]["revision"]
        assert harness.bar.resolve_permission(rev, "deny") is True
        return await task

    assert asyncio.run(verify_prompted("t_after_reset"))["text"] == pc_control.STOPPED

    # 2. Re-grant for openai/gpt-4o, then switch MODEL on same provider -> must revoke!
    harness.svc.save(pc_cloud=True)
    assert harness.svc.pc_cloud is True
    harness.configure_cloud("openai", "gpt-4.1")
    assert harness.svc.pc_cloud is False
    assert AssistantServices(root=harness.tmp_path).pc_cloud is False

    # Switching back to openai/gpt-4o must NOT resurrect old permission
    harness.configure_cloud("openai", "gpt-4o")
    assert harness.svc.pc_cloud is False
    assert asyncio.run(verify_prompted("t_after_model_switch"))["text"] == pc_control.STOPPED

    # 3. Re-grant for openai/gpt-4o, then switch PROVIDER -> must revoke!
    harness.svc.save(pc_cloud=True)
    harness.configure_cloud("deepseek", "deepseek-chat")
    assert harness.svc.pc_cloud is False
    assert AssistantServices(root=harness.tmp_path).pc_cloud is False
    assert asyncio.run(verify_prompted("t_after_provider_switch"))["text"] == pc_control.STOPPED

    # 4. Tampered desktop.json where saved pc_cloud belongs to another provider/model must load as False
    disk_path = harness.tmp_path / "desktop.json"
    data = json.loads(disk_path.read_text("utf-8"))
    data["pc_cloud"] = ["openai", "gpt-4o"]
    disk_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    reloaded = AssistantServices(root=harness.tmp_path)
    assert reloaded.profile["provider"] == "deepseek"
    assert reloaded.pc_cloud is False

    # 5. Screen-mode cloud consent also resets on provider/model switch
    harness.svc.screen = attachments.ScreenView("DISPLAY1", cloud=True)
    harness.configure_cloud("deepseek", "deepseek-flash")
    assert harness.svc.screen.cloud is False


def test_defect_malformed_desktop_json_none_provider_grants_pc_cloud(tmp_path):
    """Even with a malformed desktop.json having pc_cloud=['none', ''], provider='none' must never load pc_cloud=True."""
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, provider="none", model=""))
    data = json.loads((tmp_path / "desktop.json").read_text("utf-8"))
    data["pc_cloud"] = ["none", ""]
    (tmp_path / "desktop.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    reloaded = AssistantServices(root=tmp_path)
    assert reloaded.pc_cloud is False


# ===========================================================================
# 6. Bundle completeness: panel, Kujira, and required modules
# ===========================================================================
def test_spec_includes_command_bar_kujira_and_core_modules_and_excludes_personal_vrm():
    """AstraStandalone.spec ships ui/ (bar + Kujira), excludes white_haired_girl.vrm, and lists compact-shell modules."""
    spec_text = (ROOT / "AstraStandalone.spec").read_text(encoding="utf-8")
    tree = ast.parse(spec_text, filename="AstraStandalone.spec")
    hidden = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "hiddenimports":
            hidden = set(ast.literal_eval(node.value))
            break

    must_have_hidden = {
        "astra_assistant.app.main",
        "astra_assistant.app.ui_server",
        "astra_assistant.app.window_manager",
        "astra_assistant.app.overlay",
        "astra_assistant.app.command_bar",
        "astra_assistant.app.pc_live",
        "astra_assistant.app.pc_control",
        "astra_assistant.app.pc_vision",
        "astra_assistant.app.pc_independent",
        "astra_assistant.app.pc_cursor",
        "astra_assistant.app.pc_access",
        "astra_assistant.app.pc_commands",
        "astra_assistant.app.pc_messages",
        "astra_assistant.app.pc_windows",
        "astra_assistant.app.pc_win_input",
        "astra_assistant.app.assistant_services",
        "astra_assistant.app.desktop_api",
        "astra_assistant.app.pipeline",
        "astra_assistant.app.runtime",
        "astra_assistant.app.attachments",
        "astra_assistant.app.displays",
        "astra_assistant.app.local_vision",
        "bottle",
        "onnxruntime",
        "vosk",
        "webview",
        "webview.platforms.winforms",
        "webview.platforms.edgechromium",
        "pythonnet",
        "clr_loader",
        "comtypes.client",
        "winrt.windows.media.ocr",
        "PIL.ImageDraw",
        "PIL.ImageFont",
        "PIL.ImageChops",
        "PIL.ImageGrab",
    }
    assert not (must_have_hidden - hidden), f"Missing hiddenimports: {sorted(must_have_hidden - hidden)}"
    assert 'datas=[(str(root / "ui"), "ui")]' in spec_text
    assert 'white_haired_girl.vrm' in spec_text

    # Verify all required panel and Kujira source assets exist under ui/ (which datas ships recursively)
    for rel in (
        "ui/dashboard/bar.html",
        "ui/dashboard/bar.mjs",
        "ui/dashboard/bar.css",
        "ui/assets/command-star.svg",
        "ui/dashboard/dashboard.html",
        "ui/dashboard/dashboard.js",
        "ui/dashboard/pc_control.mjs",
        "ui/avatar/avatar.html",
        "ui/avatar/avatar.js",
        "ui/avatar/livliv_viewer.mjs",
        "ui/avatar/assets/characters/p01/model.json",
        "ui/avatar/assets/characters/kujira-seat.png",
        "ui/avatar/assets/characters/kujira-rest.png",
        "ui/avatar/assets/characters/kujira-hug.png",
        "ui/avatar/assets/characters/kujira-wave.png",
    ):
        assert (ROOT / rel).is_file() and (ROOT / rel).stat().st_size > 0, f"Missing UI/Kujira asset: {rel}"


def test_defect_spec_and_bundle_checker_module_coverage_gaps():
    """Deferred live_stt should be in spec hiddenimports, and check_pc_bundle.py should assert cold-start modules in PYZ."""
    spec_text = (ROOT / "AstraStandalone.spec").read_text(encoding="utf-8")
    tree = ast.parse(spec_text, filename="AstraStandalone.spec")
    hidden = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "hiddenimports":
            hidden = set(ast.literal_eval(node.value))
            break
    assert "astra_assistant.app.live_stt" in hidden, "Deferred import live_stt missing from AstraStandalone.spec hiddenimports"

    checker_text = (ROOT / "scripts" / "check_pc_bundle.py").read_text(encoding="utf-8")
    for mod in ("ui_server", "overlay", "window_manager", "bridge", "main", "avatar_library"):
        assert f'"{mod}"' in checker_text, f"scripts/check_pc_bundle.py does not require astra_assistant.app.{mod}"
