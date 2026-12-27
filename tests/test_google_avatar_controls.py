"""Avatar PC-control bar verification: mic, stop, event routing, privacy & timings (Neon 2 · Order #4).

Safety invariants:
- Strictly offline / local-only: sys.addaudithook blocks all non-loopback sockets,
  external DNS lookups, and os.startfile.
- Zero real API keys, zero paid/remote providers, zero real Win32 SendInput/hooks,
  zero real screen capture, zero real microphone/WASAPI I/O, temporary profile root.
- Defects are asserted honestly (never masked as expected passes) so they stay
  reproducible and automatically turn green once fixed in app/ or core/.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
import ctypes as ct
import json
import math
import os
from pathlib import Path
import queue
import re
import struct
import sys
import threading
import time
from typing import Any
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageGrab
import psutil
import pytest
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed

REPO_ROOT = Path(__file__).resolve().parents[1]
PARENT_ROOT = REPO_ROOT.parent
if str(PARENT_ROOT) not in sys.path:
    sys.path.insert(0, str(PARENT_ROOT))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from astra_assistant.app import (  # noqa: E402
    attachments,
    bridge as bridge_mod,
    cloud_ai,
    pc_commands,
    pc_control,
    pc_vision,
    pc_win_input,
    pc_windows,
    portable_core,
    runtime as runtime_mod,
)
from astra_assistant.app.assistant_services import AssistantServices  # noqa: E402
from astra_assistant.app.bridge import AstraBridge  # noqa: E402
from astra_assistant.app.cloud_session import CloudSession  # noqa: E402
from astra_assistant.app.contracts import PcmChunk  # noqa: E402
from astra_assistant.app.pipeline import Pipeline  # noqa: E402
from astra_assistant.app.portable_core import PortableCore  # noqa: E402
from astra_assistant.app.providers.memory import SQLiteMemory  # noqa: E402

from scripts.bench_google_pc import (  # noqa: E402
    FakeWin32Api,
    FakeWin32Env,
    FakeWin32Gui,
    FakeWin32Process,
    FakeWin32User,
    TARGET_HWND,
    TEST_KEY,
    _DummyMemory,
    _DummySTT,
    _FakePsutilProcess,
    _SlowTTS,
    _safety_audit_hook,
    _stats_ns,
)
from scripts.bench_deepseek_pc import make_labeled_window  # noqa: E402
from scripts.bench_google_pc03 import KeepAliveAuditServer  # noqa: E402

_AUDIT_INSTALLED = False


def _ensure_safety_hook() -> None:
    global _AUDIT_INSTALLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_safety_audit_hook)
        _AUDIT_INSTALLED = True


_ensure_safety_hook()


# ---------------------------------------------------------------------------
# Safe in-memory fakes (windows, desktop driver, audio, TTS/STT)
# ---------------------------------------------------------------------------

def build_pkg_fake_desktop(
    env: FakeWin32Env, *, pre_register_target: bool = True
) -> pc_windows.WindowsDesktop:
    """Build a real astra_assistant.app.pc_windows.WindowsDesktop bound to FakeWin32Env."""
    win_input = pc_win_input.WinInput.__new__(pc_win_input.WinInput)
    win_input.api = FakeWin32Api(env)
    win_input.user = FakeWin32User(env)
    win_input.tag = 0x13572468
    win_input.callback_type = lambda fn: fn

    desk = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    desk.gui = FakeWin32Gui(env)
    desk.process = FakeWin32Process(env)
    desk.input = win_input
    desk.user = win_input.user
    desk.targets = {}
    desk._observed_field = None
    if pre_register_target:
        desk.targets[env.target_hwnd] = (4201, 4200, 1000.0, env.window_title)
    return desk


class FakeWebViewWindow:
    def __init__(self, name: str, *, with_eval: bool = True) -> None:
        self.name = name
        self.visible = False
        self.shown_count = 0
        self.js_calls: list[str] = []
        if not with_eval:
            self.evaluate_js = None  # type: ignore[assignment]

    def show(self) -> None:
        self.visible = True
        self.shown_count += 1

    def hide(self) -> None:
        self.visible = False

    def evaluate_js(self, script: str) -> None:
        self.js_calls.append(script)


class FakeWindowManager:
    def __init__(self, avatar_win: Any = None, dashboard_win: Any = None) -> None:
        self.avatar_win = avatar_win
        self.dashboard_win = dashboard_win
        self.shown_windows: list[str] = []

    def show_window(self, name: str) -> None:
        self.shown_windows.append(name)
        win = self.dashboard_win if name == "dashboard" else self.avatar_win
        if win is not None and hasattr(win, "show"):
            win.show()

    def hide_window(self, name: str) -> None:
        win = self.dashboard_win if name == "dashboard" else self.avatar_win
        if win is not None and hasattr(win, "hide"):
            win.hide()

    def toggle_window(self, name: str) -> None:
        self.show_window(name)

    def close_all(self) -> None:
        pass


class _SilentTTS:
    def __init__(self) -> None:
        self.cache: dict[str, Any] = {}

    async def synthesize_stream(self, text: str, emotion: str = "neutral", voice: str = "xenia"):
        yield PcmChunk(pcm=b"\x00\x00" * 160, sample_rate=16000)

    async def warmup(self, *_a: Any, **_kw: Any) -> None:
        pass


class _ControlledSTT:
    def __init__(self, text: str = "", gate: asyncio.Event | None = None, on_enter: asyncio.Event | None = None) -> None:
        self.text = text
        self.gate = gate
        self.on_enter = on_enter

    async def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> str:
        if self.on_enter is not None:
            self.on_enter.set()
        if self.gate is not None:
            await self.gate.wait()
        return self.text


class _FakeLocalInference:
    def __init__(self, stt: Any = None) -> None:
        self.process = None
        self._stt = stt or _DummySTT()

    async def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> str:
        return await self._stt.transcribe(pcm, sample_rate)

    async def synthesize_stream(self, text: str, emotion: str = "neutral", voice: str = "xenia"):
        yield PcmChunk(pcm=b"\x00\x00" * 160, sample_rate=16000)

    async def warmup(self, *_a: Any, **_kw: Any) -> None:
        pass

    async def close(self, shutdown: bool = False) -> None:
        pass


class _MockCaptureController:
    """Replaces PortableCore capture thread with safe in-memory state (zero WASAPI)."""

    def __init__(self) -> None:
        self.running = False
        self.start_calls = 0
        self.stop_calls = 0
        self.configured: list[tuple[Any, Any]] = []
        self.fail_start = False
        self.error_msg = ""

    def attach(self, core: PortableCore) -> None:
        def configure_capture(model: Any, wake: Any = None, *, stream_id: int | None = None) -> None:
            self.configured.append((model, wake))

        def start_audio_capture() -> bool:
            self.start_calls += 1
            if self.fail_start:
                self.error_msg = "Тестовая ошибка микрофона"
                return False
            self.error_msg = ""
            self.running = True
            return True

        def stop_audio_capture() -> None:
            self.stop_calls += 1
            self.running = False

        def capture_running() -> bool:
            return self.running

        def audio_error() -> str:
            return self.error_msg

        def write_pcm(epoch: int, pcm: bytes, sample_rate: int) -> bool:
            return epoch == core._epoch

        def drain_playback(epoch: int) -> bool:
            return epoch == core._epoch

        def release_output(epoch: Any) -> None:
            pass

        core.configure_capture = configure_capture  # type: ignore[method-assign]
        core.start_audio_capture = start_audio_capture  # type: ignore[method-assign]
        core.stop_audio_capture = stop_audio_capture  # type: ignore[method-assign]
        core.capture_running = capture_running  # type: ignore[method-assign]
        core.audio_error = audio_error  # type: ignore[method-assign]
        core.write_pcm = write_pcm  # type: ignore[method-assign]
        core.drain_playback = drain_playback  # type: ignore[method-assign]
        core.release_output = release_output  # type: ignore[method-assign]


class LiveTestHarness:
    """Starts a real Runtime + PortableCore WS hub + AstraBridge on 127.0.0.1 (no audio/OS side effects)."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        avatar_win: Any = None,
        dashboard_win: Any = None,
        use_mock_capture: bool = True,
        stt: Any = None,
    ) -> None:
        self.tmp_path = tmp_path
        self.avatar_win = avatar_win
        self.dashboard_win = dashboard_win
        self.wm = FakeWindowManager(avatar_win, dashboard_win) if (avatar_win or dashboard_win) else None
        self.use_mock_capture = use_mock_capture
        self.capture = _MockCaptureController()
        self.stt = stt or _DummySTT()
        self.tts = _SilentTTS()
        self.bridge: AstraBridge | None = None
        self.runtime: runtime_mod.Runtime | None = None
        self._patches: list[Any] = []

    def __enter__(self) -> "LiveTestHarness":
        self._patches = [
            patch.object(bridge_mod, "HAS_CORE", False),
            patch.object(bridge_mod, "HAS_JARVIS", False),
            patch.object(runtime_mod, "SQLiteMemory", side_effect=lambda: SQLiteMemory(self.tmp_path / "mem.sqlite")),
            patch.object(
                runtime_mod,
                "AssistantServices",
                side_effect=lambda: AssistantServices(root=self.tmp_path / "profile"),
                create=True,
            ),
            patch("astra_assistant.app.assistant_services.AssistantServices",
                  side_effect=lambda *a, **kw: AssistantServices(root=self.tmp_path / "profile")),
            patch("astra_assistant.app.inference.LocalInference", side_effect=lambda **_kw: _FakeLocalInference(self.stt)),
            patch("astra_assistant.app.live_stt.use_live_vosk", return_value=False),
        ]
        # Avoid recursion when patching AssistantServices by capturing original class first
        orig_as = AssistantServices
        self._patches[3] = patch.object(
            runtime_mod,
            "SQLiteMemory",
            side_effect=lambda: SQLiteMemory(self.tmp_path / "mem.sqlite"),
        )
        self._patches[4] = patch(
            "astra_assistant.app.assistant_services.AssistantServices",
            side_effect=lambda *a, **kw: orig_as(root=self.tmp_path / "profile"),
        )
        # Deduplicate patch list cleanly
        self._patches = [
            patch.object(bridge_mod, "HAS_CORE", False),
            patch.object(bridge_mod, "HAS_JARVIS", False),
            patch.object(runtime_mod, "SQLiteMemory", side_effect=lambda: SQLiteMemory(self.tmp_path / "mem.sqlite")),
            patch(
                "astra_assistant.app.assistant_services.AssistantServices",
                side_effect=lambda *a, **kw: orig_as(root=self.tmp_path / "profile"),
            ),
            patch("astra_assistant.app.inference.LocalInference", side_effect=lambda **_kw: _FakeLocalInference(self.stt)),
            patch("astra_assistant.app.live_stt.use_live_vosk", return_value=False),
        ]
        for p in self._patches:
            p.start()

        self.bridge = AstraBridge(
            avatar_window=self.avatar_win,
            dashboard_window=self.dashboard_win,
            window_manager=self.wm,
        )
        self.bridge.start_background_workers()
        self.runtime = self.bridge._runtime
        assert self.runtime is not None
        self.runtime.pipeline.tts = self.tts
        self.runtime.pipeline.stt = self.stt
        if self.use_mock_capture:
            self.capture.attach(self.runtime.core)
        return self

    def __exit__(self, *exc_info: Any) -> None:
        try:
            if self.bridge is not None:
                self.bridge.stop_background_workers()
        finally:
            for p in reversed(self._patches):
                p.stop()
            self._patches.clear()


async def open_ws_role(url: str, token: str, role: str):
    """Connect and authenticate a real loopback WebSocket client for role 'avatar' or 'dashboard'."""
    ws = await ws_connect(url, open_timeout=5, close_timeout=2)
    await ws.send(json.dumps({"v": 1, "type": "auth", "role": role, "token": token}))
    ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
    assert ready == {"v": 1, "type": "ready"}, f"Unexpected handshake reply: {ready}"
    return ws


async def drain_json_messages(ws: Any, *, timeout: float = 0.15) -> list[dict[str, Any]]:
    """Collect all queued JSON messages until idle timeout."""
    items: list[dict[str, Any]] = []
    while True:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        except (TimeoutError, ConnectionClosed):
            break
        if isinstance(raw, str):
            items.append(json.loads(raw))
    return items


async def wait_for_event(
    ws: Any, predicate: Any, *, timeout: float = 3.0, collected: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Read JSON frames from WS until predicate(msg) is True."""
    deadline = time.perf_counter() + timeout
    while True:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for expected WebSocket event")
        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        if not isinstance(raw, str):
            continue
        msg = json.loads(raw)
        if collected is not None:
            collected.append(msg)
        if predicate(msg):
            return msg


# ---------------------------------------------------------------------------
# Group 1: Bridge contract, no unrequested microphone & avatar_controls gating
# ---------------------------------------------------------------------------

def test_bridge_idle_defaults_and_no_unrequested_microphone(tmp_path: Path) -> None:
    avatar_win = FakeWebViewWindow("avatar")
    dash_win = FakeWebViewWindow("dashboard")

    with patch.object(bridge_mod, "HAS_CORE", False), patch.object(bridge_mod, "HAS_JARVIS", False):
        idle_bridge = AstraBridge()
        assert idle_bridge.get_avatar_pc_state() == {"mic": False, "active": False}
        assert idle_bridge.open_avatar_pc() is False
        assert idle_bridge.stop_pc_control() is False
        assert idle_bridge.toggle_offline_stt(True) is False
        assert idle_bridge.toggle_offline_stt(False) is False

    with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
        assert h.bridge is not None and h.runtime is not None
        # Microphone must NEVER start automatically on bridge/runtime startup or queries
        assert h.capture.start_calls == 0
        assert h.runtime.core.capture_running() is False
        assert h.runtime.pipeline.avatar_controls is True

        state = h.bridge.get_avatar_pc_state()
        assert set(state.keys()) == {"mic", "active"}
        assert all(type(v) is bool for v in state.values())
        assert state == {"mic": False, "active": False}

        assert h.bridge.open_avatar_pc() is True
        assert h.bridge.stop_pc_control() is False
        assert h.capture.start_calls == 0
        assert h.runtime.core.capture_running() is False
        assert h.runtime.services.pc.active is False


def test_open_avatar_pc_focuses_dashboard_without_submitting_task(tmp_path: Path) -> None:
    avatar_win = FakeWebViewWindow("avatar")
    dash_win = FakeWebViewWindow("dashboard")

    with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
        assert h.bridge is not None and h.runtime is not None and h.wm is not None
        submitted: list[Any] = []
        orig_submit = h.runtime.submit

        def spy_submit(*a: Any, **kw: Any) -> Any:
            submitted.append((a, kw))
            return orig_submit(*a, **kw)

        with patch.object(h.runtime, "submit", side_effect=spy_submit):
            ok = h.bridge.open_avatar_pc()

        assert ok is True
        assert h.wm.shown_windows == ["dashboard"]
        assert dash_win.visible is True
        assert dash_win.js_calls == ["window.dispatchEvent(new Event('astra-open-pc'))"]
        assert submitted == []
        assert h.capture.start_calls == 0
        assert h.runtime.services.pc.active is False


def test_toggle_offline_stt_validation_and_pipeline_avatar_controls_gating(tmp_path: Path) -> None:
    avatar_win = FakeWebViewWindow("avatar")
    dash_win = FakeWebViewWindow("dashboard")

    with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
        assert h.bridge is not None and h.runtime is not None

        for bad in (1, 0, "true", "false", None, [], {}):
            with pytest.raises(ValueError):
                h.bridge.toggle_offline_stt(bad)  # type: ignore[arg-type]
        assert h.capture.start_calls == 0

        published: list[dict[str, Any]] = []
        orig_pub = h.runtime.core.publish

        def spy_pub(raw: str) -> None:
            published.append(json.loads(raw))
            orig_pub(raw)

        with patch.object(h.runtime.core, "publish", side_effect=spy_pub):
            # 1. With avatar_controls = False: zero avatar.overlay controls emitted
            h.runtime.pipeline.avatar_controls = False
            assert h.bridge.toggle_offline_stt(True) is True
            h.runtime.pipeline.emit("mic.level", level=0.55, speech=True)
            assert h.bridge.toggle_offline_stt(False) is True
            overlays_off = [e for e in published if e["type"] == "avatar.overlay" and "controls" in e]
            assert overlays_off == []

            # 2. With avatar_controls = True: strict minimal controls mirrored
            published.clear()
            h.runtime.pipeline.avatar_controls = True
            assert h.bridge.toggle_offline_stt(True) is True
            assert h.bridge.get_avatar_pc_state() == {"mic": True, "active": False}
            h.runtime.pipeline.emit("mic.level", level=0.42, speech=True)
            assert h.bridge.toggle_offline_stt(False) is True
            assert h.bridge.get_avatar_pc_state() == {"mic": False, "active": False}

            overlays_on = [e for e in published if e["type"] == "avatar.overlay" and "controls" in e]
            assert overlays_on == [
                {"v": 1, "type": "avatar.overlay", "controls": {"mic": True}},
                {"v": 1, "type": "avatar.overlay", "controls": {"level": 0.42}},
                {"v": 1, "type": "avatar.overlay", "controls": {"mic": False}},
            ]


# ---------------------------------------------------------------------------
# Group 2: Both core architectures (PortableCore live WS + Rust core code)
#          and strict privacy of the avatar WebSocket channel
# ---------------------------------------------------------------------------

def test_both_core_architectures_avatar_overlay_routing_and_readonly_channel(tmp_path: Path) -> None:
    # 1. Static audit of native Rust core (core/src/ws_hub.rs + core/src/api.rs)
    ws_hub_src = (REPO_ROOT / "core" / "src" / "ws_hub.rs").read_text(encoding="utf-8")
    api_src = (REPO_ROOT / "core" / "src" / "api.rs").read_text(encoding="utf-8")

    # api::publish allows any v1 JSON object <= 64 KiB (preserving nested `controls`)
    assert 'if v["v"] != 1 || !v["type"].is_string()' in api_src
    assert "hub::broadcast_json(v);" in api_src
    # ws_hub::client routes ONLY avatar.state / avatar.cue / avatar.overlay to avatar clients
    assert (
        'if avatar!=matches!(kind["type"].as_str(),Some("avatar.state"|"avatar.cue"|"avatar.overlay")) {continue;}'
        in ws_hub_src
    )
    # Avatar WebSocket is strictly read-only in Rust ws_hub
    assert "Some(Ok(Message::Text(text))) if !avatar=>" in ws_hub_src

    # 2. Live verification on local PortableCore (127.0.0.1 WebSocket)
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            cfg = h.bridge.get_ws_config()
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            try:
                assert h.bridge.toggle_offline_stt(True) is True
                h.runtime.pipeline.emit("mic.level", level=0.33, speech=True)
                h.runtime.pipeline.emit("avatar.overlay", controls={"active": True})
                h.runtime.pipeline.emit("avatar.overlay", controls={"active": False})
                assert h.bridge.toggle_offline_stt(False) is True

                av_msgs = await drain_json_messages(av_ws, timeout=0.25)
                db_msgs = await drain_json_messages(db_ws, timeout=0.25)

                # Avatar received ONLY avatar.overlay with minimal controls
                assert [m for m in av_msgs if m["type"] == "avatar.overlay"] == [
                    {"v": 1, "type": "avatar.overlay", "controls": {"mic": True}},
                    {"v": 1, "type": "avatar.overlay", "controls": {"level": 0.33}},
                    {"v": 1, "type": "avatar.overlay", "controls": {"active": True}},
                    {"v": 1, "type": "avatar.overlay", "controls": {"active": False}},
                    {"v": 1, "type": "avatar.overlay", "controls": {"mic": False}},
                ]
                assert all(m["type"].startswith("avatar.") for m in av_msgs)
                # Dashboard received mic.state & mic.level, NEVER avatar.overlay
                assert any(m["type"] == "mic.state" and m["running"] is True for m in db_msgs)
                assert any(m["type"] == "mic.level" and m["level"] == 0.33 for m in db_msgs)
                assert any(m["type"] == "mic.state" and m["running"] is False for m in db_msgs)
                assert not any(m["type"].startswith("avatar.") for m in db_msgs)

                # Avatar channel must be strictly read-only (sending chat.send closes WS and never executes)
                handled_from_avatar: list[Any] = []
                orig_handle = h.runtime.handle

                def spy_handle(msg: dict[str, Any], pcm: bytes) -> None:
                    handled_from_avatar.append(msg)
                    orig_handle(msg, pcm)

                with patch.object(h.runtime, "handle", side_effect=spy_handle):
                    await av_ws.send(json.dumps({
                        "v": 1, "type": "chat.send", "id": "evil1", "mode": "chat", "text": "привет"
                    }))
                    with pytest.raises(ConnectionClosed):
                        await asyncio.wait_for(av_ws.recv(), timeout=2.0)
                assert not any(m.get("id") == "evil1" for m in handled_from_avatar)
            finally:
                await av_ws.close()
                await db_ws.close()

    asyncio.run(_exercise())


def test_avatar_channel_strict_privacy_no_leaks(tmp_path: Path) -> None:
    """No text, screenshots, tokens, keys, history, or window titles may ever reach the avatar WS."""
    secret_key = "sk-canary-deepseek-key-987654321"
    secret_window = "СекретныйБанк — Баланс 9912345"
    secret_prompt = "нажми СекретнаяКнопка КодДоступа778899"
    secret_chat_q = "Сохрани мой секретный пин 554433"
    secret_chat_a = "СекретныйОтветИзИстории 112233"

    async def _exercise() -> None:
        server = KeepAliveAuditServer()
        await server.start()
        img = make_labeled_window(1920, 1080, mode="mixed")
        try:
            avatar_win = FakeWebViewWindow("avatar")
            dash_win = FakeWebViewWindow("dashboard")
            with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
                assert h.bridge is not None and h.runtime is not None
                h.runtime.services.profile["provider"] = "deepseek"
                h.runtime.services.profile["model"] = "deepseek-flash"

                env = FakeWin32Env(1920, 1080, extra_windows=3)
                env.window_title = secret_window
                desk = build_pkg_fake_desktop(env)
                h.runtime.services.pc.driver_factory = lambda: desk

                pre_imgs = [img.copy() for _ in range(5)]
                server.configure(
                    responses=[
                        '{"action":"click","x":400,"y":240}',
                        '{"action":"done","text":"СекретныйИтогГотов."}',
                    ],
                    keep_alive=True,
                )

                cfg = h.bridge.get_ws_config()
                av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
                db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")

                seen_tokens: list[str] = []
                db_all: list[dict[str, Any]] = []
                av_all: list[dict[str, Any]] = []

                async def approve_reviews() -> None:
                    while True:
                        msg = await wait_for_event(
                            db_ws,
                            lambda m: m["type"] in {"pc.review", "chat.done"},
                            timeout=6.0,
                            collected=db_all,
                        )
                        if msg["type"] == "pc.review":
                            seen_tokens.append(msg["token"])
                            if msg.get("preview"):
                                b64 = h.bridge.pc_preview(msg["token"])
                                assert b64 and len(b64) > 100
                            assert h.bridge.resolve_pc_review(msg["token"], 0) is True
                        elif msg["type"] == "chat.done":
                            break

                with (
                    patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                    patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
                    patch.object(h.runtime.services.keys, "require", return_value=secret_key),
                    patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()),
                    patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
                ):
                    # 1. Mic toggle + level
                    assert h.bridge.toggle_offline_stt(True) is True
                    h.runtime.pipeline.emit("mic.level", level=0.61, speech=True)

                    # 2. Full DeepSeek PC task with review + JPEG preview + window title + key
                    h.bridge.process_user_message(f"ПК, {secret_prompt}")
                    await approve_reviews()

                    # 3. Local screenshot into chat (chat.screen with token)
                    h.runtime.pipeline.emit("chat.screen", id="scr1", token="tok_screen_canary_abcdef1234567890")

                    # 4. Ordinary chat turn with history & emotion cue
                    async def fake_stream(*_a: Any, **_kw: Any):
                        yield f"[emotion:happy] {secret_chat_a}"

                    with patch.object(h.runtime.services, "stream", side_effect=fake_stream):
                        h.bridge.process_user_message(secret_chat_q)
                        await wait_for_event(
                            db_ws, lambda m: m["type"] == "chat.done", timeout=5.0, collected=db_all
                        )

                    assert h.bridge.toggle_offline_stt(False) is True

                av_all.extend(await drain_json_messages(av_ws, timeout=0.3))
                await av_ws.close()
                await db_ws.close()
                for leftover in pre_imgs:
                    leftover.close()

                # Verify reviews and tokens really occurred on dashboard
                assert len(seen_tokens) == 2
                assert any(m["type"] == "pc.review" and secret_window in str(m) for m in db_all)

                # Inspect EVERY single frame delivered to avatar channel
                assert len(av_all) >= 4
                forbidden_markers = [
                    secret_key,
                    secret_window,
                    "СекретныйБанк",
                    "СекретнаяКнопка",
                    "778899",
                    secret_chat_q,
                    secret_chat_a,
                    "554433",
                    "112233",
                    "СекретныйИтогГотов",
                    "tok_screen_canary",
                    "/9j/",
                    "base64",
                    "pc.review",
                    "pc.status",
                    "chat.delta",
                    "chat.screen",
                    "chat.user",
                    *seen_tokens,
                ]
                for frame in av_all:
                    assert frame["type"] in {"avatar.state", "avatar.cue", "avatar.overlay"}, (
                        f"Forbidden event type on avatar channel: {frame}"
                    )
                    if frame["type"] == "avatar.overlay" and "controls" in frame:
                        assert set(frame.keys()) == {"v", "type", "controls"}
                        ctrl = frame["controls"]
                        assert isinstance(ctrl, dict) and set(ctrl.keys()) <= {"mic", "level", "active"}
                        for k, v in ctrl.items():
                            if k in ("mic", "active"):
                                assert type(v) is bool
                            else:
                                assert type(v) in (int, float) and math.isfinite(v)
                    raw = json.dumps(frame, ensure_ascii=False)
                    for marker in forbidden_markers:
                        assert marker not in raw, f"Privacy leak on avatar WS: {marker!r} in {raw}"
        finally:
            img.close()
            await server.stop()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# Group 3: Rapid start/stop, stop during pc.review, DeepSeek main path & cancel
# ---------------------------------------------------------------------------

def test_rapid_mic_start_stop_consistency(tmp_path: Path) -> None:
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            cfg = h.bridge.get_ws_config()
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            try:
                ns_toggles: list[int] = []
                for _ in range(15):
                    t0 = time.perf_counter_ns()
                    assert h.bridge.toggle_offline_stt(True) is True
                    assert h.bridge.toggle_offline_stt(False) is True
                    ns_toggles.append(time.perf_counter_ns() - t0)

                msgs = await drain_json_messages(av_ws, timeout=0.3)
                mic_events = [
                    m["controls"]["mic"]
                    for m in msgs
                    if m["type"] == "avatar.overlay" and "mic" in m.get("controls", {})
                ]
                assert len(mic_events) == 30
                assert mic_events == [True, False] * 15
                assert h.bridge.get_avatar_pc_state() == {"mic": False, "active": False}
                assert h.runtime.core.capture_running() is False
                print(f"\n[METRIC] rapid_mic_on_off_cycle: {json.dumps(_stats_ns(ns_toggles))}")
            finally:
                await av_ws.close()

    asyncio.run(_exercise())


def test_stop_pc_control_during_review_dialog_cancels_immediately(tmp_path: Path) -> None:
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            env = FakeWin32Env(1920, 1080)
            desk = build_pkg_fake_desktop(env)
            h.runtime.services.pc.driver_factory = lambda: desk

            cfg = h.bridge.get_ws_config()
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            ns_stop: list[int] = []
            try:
                with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                    for _ in range(5):
                        env.reset_counters()
                        h.bridge.process_user_message("ПК, клик 120 80")
                        review = await wait_for_event(db_ws, lambda m: m["type"] == "pc.review", timeout=3.0)
                        token = review["token"]

                        # While review dialog is open, stop button MUST be available (`active=True`)
                        assert h.bridge.get_avatar_pc_state()["active"] is True
                        await wait_for_event(
                            av_ws,
                            lambda m: m["type"] == "avatar.overlay" and m.get("controls") == {"active": True},
                            timeout=2.0,
                        )

                        env.cancel_event = h.runtime.services.pc._stop
                        t0 = time.perf_counter_ns()
                        assert h.bridge.stop_pc_control() is True
                        assert h.bridge.get_avatar_pc_state()["active"] is False

                        done = await wait_for_event(db_ws, lambda m: m["type"] == "chat.done", timeout=3.0)
                        await wait_for_event(
                            av_ws,
                            lambda m: m["type"] == "avatar.overlay" and m.get("controls") == {"active": False},
                            timeout=2.0,
                        )
                        ns_stop.append(time.perf_counter_ns() - t0)

                        assert pc_control.STOPPED in done["text"]
                        assert h.bridge.resolve_pc_review(token, 0) is False
                        assert h.bridge.pc_preview(token) is None
                        assert len(env.events) == 0
                        assert env.actions_after_cancel_non_cleanup == 0
                print(f"\n[METRIC] stop_pc_control_during_review: {json.dumps(_stats_ns(ns_stop))}")
            finally:
                await av_ws.close()
                await db_ws.close()

    asyncio.run(_exercise())


def test_deepseek_main_path_and_stop_pc_control_during_deepseek_wait(tmp_path: Path) -> None:
    async def _exercise() -> None:
        server = KeepAliveAuditServer()
        await server.start()
        img = make_labeled_window(1920, 1080, mode="mixed")
        try:
            avatar_win = FakeWebViewWindow("avatar")
            dash_win = FakeWebViewWindow("dashboard")
            with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
                assert h.bridge is not None and h.runtime is not None
                h.runtime.services.profile["provider"] = "deepseek"
                h.runtime.services.profile["model"] = "deepseek-flash"

                env = FakeWin32Env(1920, 1080)
                desk = build_pkg_fake_desktop(env)
                h.runtime.services.pc.driver_factory = lambda: desk

                cfg = h.bridge.get_ws_config()
                av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
                db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
                try:
                    with (
                        patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                        patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
                        patch.object(h.runtime.services.keys, "require", return_value=TEST_KEY),
                        patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
                    ):
                        # Part A: DeepSeek main path (click + done) works end-to-end with avatar_controls=True
                        pre_a = [img.copy() for _ in range(4)]
                        server.configure(
                            responses=[
                                '{"action":"click","x":400,"y":240}',
                                '{"action":"done","text":"Готово через DeepSeek."}',
                            ],
                            keep_alive=True,
                        )
                        with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_a.pop()):
                            h.bridge.process_user_message("ПК, нажми Сохранить")
                            while True:
                                m = await wait_for_event(
                                    db_ws, lambda x: x["type"] in {"pc.review", "chat.done"}, timeout=5.0
                                )
                                if m["type"] == "pc.review":
                                    assert h.bridge.resolve_pc_review(m["token"], 0) is True
                                else:
                                    assert "Выполнено действий — 1." in m["text"]
                                    break
                        for leftover in pre_a:
                            leftover.close()
                        assert server.total_connections == 1
                        assert len(server.requests) == 2
                        assert await server.wait_zero_connections(1.5) == 0
                        assert env.foreign_window_inputs == 0

                        av_a = await drain_json_messages(av_ws, timeout=0.2)
                        active_seq = [
                            m["controls"]["active"]
                            for m in av_a
                            if m["type"] == "avatar.overlay" and "active" in m.get("controls", {})
                        ]
                        assert active_seq == [True, False]

                        # Part B: Stop during hung DeepSeek wait (pre-TTFT and mid-stream)
                        ns_stop_ds: list[int] = []
                        for mode in ("hang_pre_ttft", "hang_mid_stream", "hang_mid_stream", "hang_pre_ttft", "hang_mid_stream"):
                            env.reset_counters()
                            pre_b = [img.copy() for _ in range(2)]
                            server.configure(
                                responses=['{"action":"click","x":400,"y":240}'],
                                default_mode=mode,
                                keep_alive=True,
                            )
                            with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_b.pop()):
                                h.bridge.process_user_message("ПК, выполни задачу")
                                rev = await wait_for_event(db_ws, lambda x: x["type"] == "pc.review", timeout=3.0)
                                assert h.bridge.resolve_pc_review(rev["token"], 0) is True
                                await asyncio.wait_for(server.in_hang.wait(), timeout=4.0)
                                if mode == "hang_mid_stream":
                                    await asyncio.sleep(0.005)

                                assert h.bridge.get_avatar_pc_state()["active"] is True
                                env.cancel_event = h.runtime.services.pc._stop
                                t0 = time.perf_counter_ns()
                                assert h.bridge.stop_pc_control() is True
                                done = await wait_for_event(db_ws, lambda x: x["type"] == "chat.done", timeout=3.0)
                                await wait_for_event(
                                    av_ws,
                                    lambda m: m["type"] == "avatar.overlay" and m.get("controls") == {"active": False},
                                    timeout=2.0,
                                )
                                ns_stop_ds.append(time.perf_counter_ns() - t0)

                            for leftover in pre_b:
                                leftover.close()
                            assert pc_control.STOPPED in done["text"]
                            assert len(env.events) == 0
                            assert env.actions_after_cancel_non_cleanup == 0
                            assert await server.wait_zero_connections(1.5) == 0
                            assert h.bridge.get_avatar_pc_state()["active"] is False

                        print(f"\n[METRIC] stop_pc_control_during_deepseek_wait: {json.dumps(_stats_ns(ns_stop_ds))}")
                finally:
                    await av_ws.close()
                    await db_ws.close()
        finally:
            img.close()
            await server.stop()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# Group 4: Interruption by new speech & recovery after WebSocket reconnect
# ---------------------------------------------------------------------------

def test_new_speech_interrupts_active_pc_task_on_speech_start_and_utterance(tmp_path: Path) -> None:
    async def _exercise() -> None:
        server = KeepAliveAuditServer()
        await server.start()
        img = make_labeled_window(1920, 1080, mode="mixed")
        try:
            avatar_win = FakeWebViewWindow("avatar")
            dash_win = FakeWebViewWindow("dashboard")
            with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
                assert h.bridge is not None and h.runtime is not None
                h.runtime.services.profile["provider"] = "deepseek"
                h.runtime.services.profile["model"] = "deepseek-flash"
                h.runtime.services.profile["wake_only"] = False

                env = FakeWin32Env(1920, 1080)
                desk = build_pkg_fake_desktop(env)
                h.runtime.services.pc.driver_factory = lambda: desk

                cfg = h.bridge.get_ws_config()
                av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
                db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
                try:
                    with (
                        patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                        patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
                        patch.object(h.runtime.services.keys, "require", return_value=TEST_KEY),
                        patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
                    ):
                        # Part A: speech.start interrupts active DeepSeek wait immediately
                        assert h.bridge.toggle_offline_stt(True) is True
                        pre_a = [img.copy() for _ in range(2)]
                        server.configure(
                            responses=['{"action":"click","x":400,"y":240}'],
                            default_mode="hang_mid_stream",
                            keep_alive=True,
                        )
                        with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_a.pop()):
                            h.bridge.process_user_message("ПК, нажми кнопку")
                            rev = await wait_for_event(db_ws, lambda x: x["type"] == "pc.review", timeout=3.0)
                            assert h.bridge.resolve_pc_review(rev["token"], 0) is True
                            await asyncio.wait_for(server.in_hang.wait(), timeout=4.0)
                            assert h.bridge.get_avatar_pc_state() == {"mic": True, "active": True}

                            env.cancel_event = h.runtime.services.pc._stop
                            t0 = time.perf_counter_ns()
                            h.runtime.loop.call_soon_threadsafe(h.runtime.handle, {"type": "speech.start"}, b"")
                            done_a = await wait_for_event(db_ws, lambda x: x["type"] == "chat.done", timeout=3.0)
                            dt_speech_start_ms = round((time.perf_counter_ns() - t0) / 1_000_000.0, 3)

                        for leftover in pre_a:
                            leftover.close()
                        assert pc_control.STOPPED in done_a["text"]
                        assert len(env.events) == 0
                        assert await server.wait_zero_connections(1.5) == 0
                        assert h.bridge.get_avatar_pc_state() == {"mic": True, "active": False}
                        print(f"\n[METRIC] interrupt_deepseek_by_speech_start_ms: {dt_speech_start_ms}")

                        # Part B: New speech utterance interrupts pending pc.review & runs the new command
                        env.reset_counters()
                        h.bridge.process_user_message("ПК, клик 120 80")
                        rev_b = await wait_for_event(db_ws, lambda x: x["type"] == "pc.review", timeout=3.0)
                        stale_tok = rev_b["token"]
                        assert h.bridge.get_avatar_pc_state() == {"mic": True, "active": True}

                        h.runtime.loop.call_soon_threadsafe(
                            h.runtime.handle, {"type": "speech", "text": "который час"}, b""
                        )
                        done_events: list[dict[str, Any]] = []
                        while len(done_events) < 2:
                            m = await wait_for_event(db_ws, lambda x: x["type"] == "chat.done", timeout=4.0)
                            done_events.append(m)

                        assert any(m.get("cancelled") is True for m in done_events)
                        assert any("Сейчас " in m.get("text", "") and m.get("cancelled") is False for m in done_events)
                        assert h.bridge.resolve_pc_review(stale_tok, 0) is False
                        assert len(env.events) == 0
                        assert h.bridge.get_avatar_pc_state() == {"mic": True, "active": False}

                        # Part C: Speech arriving when mic is OFF must be ignored (never starts mic or turn)
                        assert h.bridge.toggle_offline_stt(False) is True
                        await drain_json_messages(db_ws, timeout=0.15)
                        h.runtime.loop.call_soon_threadsafe(
                            h.runtime.handle, {"type": "speech", "text": "который час"}, b""
                        )
                        after_off = await drain_json_messages(db_ws, timeout=0.25)
                        assert not any(m["type"] == "chat.done" for m in after_off)
                        assert h.bridge.get_avatar_pc_state() == {"mic": False, "active": False}
                finally:
                    await av_ws.close()
                    await db_ws.close()
        finally:
            img.close()
            await server.stop()

    asyncio.run(_exercise())


def test_avatar_ws_reconnect_recovery_resyncs_state_and_stop_still_works(tmp_path: Path) -> None:
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            env = FakeWin32Env(1920, 1080)
            desk = build_pkg_fake_desktop(env)
            h.runtime.services.pc.driver_factory = lambda: desk

            cfg = h.bridge.get_ws_config()
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            av_ws1 = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            try:
                # Confirm initial connection delivers events
                h.runtime.pipeline.emit("mic.level", level=0.11, speech=False)
                ev1 = await wait_for_event(av_ws1, lambda m: m["type"] == "avatar.overlay", timeout=2.0)
                assert ev1 == {"v": 1, "type": "avatar.overlay", "controls": {"level": 0.11}}

                # Drop avatar WebSocket connection
                await av_ws1.close()
                await asyncio.sleep(0.05)

                # While avatar is disconnected: start mic & start a PC review task
                assert h.bridge.toggle_offline_stt(True) is True
                with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                    h.bridge.process_user_message("ПК, клик 120 80")
                    await wait_for_event(db_ws, lambda m: m["type"] == "pc.review", timeout=3.0)

                    # Reconnect avatar WebSocket & run sync (as avatar.js onState('ready') -> pcBar.sync())
                    t_rec0 = time.perf_counter_ns()
                    av_ws2 = await open_ws_role(cfg["url"], cfg["token"], "avatar")
                    synced_state = h.bridge.get_avatar_pc_state()
                    rec_ms = round((time.perf_counter_ns() - t_rec0) / 1_000_000.0, 3)

                    try:
                        assert synced_state == {"mic": True, "active": True}

                        # Live level stream resumes on reconnected WS
                        h.runtime.pipeline.emit("mic.level", level=0.77, speech=True)
                        ev2 = await wait_for_event(av_ws2, lambda m: m["type"] == "avatar.overlay", timeout=2.0)
                        assert ev2 == {"v": 1, "type": "avatar.overlay", "controls": {"level": 0.77}}

                        # Stop button works immediately after reconnect (stops both PC task & mic)
                        assert h.bridge.stop_pc_control() is True
                        assert h.bridge.toggle_offline_stt(False) is True
                        await wait_for_event(db_ws, lambda m: m["type"] == "chat.done", timeout=3.0)

                        tail = await drain_json_messages(av_ws2, timeout=0.25)
                        ctrls = [m["controls"] for m in tail if m["type"] == "avatar.overlay" and "controls" in m]
                        assert {"active": False} in ctrls
                        assert {"mic": False} in ctrls
                        assert h.bridge.get_avatar_pc_state() == {"mic": False, "active": False}
                        assert len(env.events) == 0
                        print(f"\n[METRIC] ws_reconnect_plus_state_sync_ms: {rec_ms}")
                    finally:
                        await av_ws2.close()
            finally:
                await db_ws.close()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# Group 5: Delivery latency & event payload budget + regular chat / voice scroll
# ---------------------------------------------------------------------------

def test_avatar_overlay_delivery_latency_and_payload_budget(tmp_path: Path) -> None:
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            cfg = h.bridge.get_ws_config()
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            try:
                ns_level: list[int] = []
                ns_mic: list[int] = []
                ns_active: list[int] = []
                bytes_level: list[int] = []
                bytes_mic: list[int] = []
                bytes_active: list[int] = []

                # Warm up 1 message
                h.runtime.pipeline.emit("mic.level", level=0.1, speech=False)
                await asyncio.wait_for(av_ws.recv(), timeout=2.0)

                for i in range(40):
                    val = round((i % 10) / 10.0, 3)
                    t0 = time.perf_counter_ns()
                    h.runtime.pipeline.emit("mic.level", level=val, speech=bool(i % 2))
                    raw = await asyncio.wait_for(av_ws.recv(), timeout=2.0)
                    ns_level.append(time.perf_counter_ns() - t0)
                    bytes_level.append(len(raw.encode("utf-8")))
                    msg = json.loads(raw)
                    assert msg == {"v": 1, "type": "avatar.overlay", "controls": {"level": val}}

                for i in range(20):
                    flag = bool(i % 2 == 0)
                    t0 = time.perf_counter_ns()
                    h.runtime.pipeline.emit("mic.state", running=flag, message="Слушаю" if flag else "Выключен")
                    raw = await asyncio.wait_for(av_ws.recv(), timeout=2.0)
                    ns_mic.append(time.perf_counter_ns() - t0)
                    bytes_mic.append(len(raw.encode("utf-8")))
                    msg = json.loads(raw)
                    assert msg == {"v": 1, "type": "avatar.overlay", "controls": {"mic": flag}}

                for i in range(20):
                    flag = bool(i % 2 == 0)
                    t0 = time.perf_counter_ns()
                    h.runtime.pipeline.emit("avatar.overlay", controls={"active": flag})
                    raw = await asyncio.wait_for(av_ws.recv(), timeout=2.0)
                    ns_active.append(time.perf_counter_ns() - t0)
                    bytes_active.append(len(raw.encode("utf-8")))
                    msg = json.loads(raw)
                    assert msg == {"v": 1, "type": "avatar.overlay", "controls": {"active": flag}}

                assert max(bytes_level) < 128
                assert max(bytes_mic) < 128
                assert max(bytes_active) < 128

                summary = {
                    "level_delivery_ms": _stats_ns(ns_level),
                    "level_bytes_min_max": [min(bytes_level), max(bytes_level)],
                    "level_estimated_8hz_bytes_per_sec": round(8.0 * (sum(bytes_level) / len(bytes_level)), 1),
                    "mic_delivery_ms": _stats_ns(ns_mic),
                    "mic_bytes_min_max": [min(bytes_mic), max(bytes_mic)],
                    "active_delivery_ms": _stats_ns(ns_active),
                    "active_bytes_min_max": [min(bytes_active), max(bytes_active)],
                }
                print(f"\n[METRIC] avatar_overlay_ws_delivery: {json.dumps(summary)}")
            finally:
                await av_ws.close()

    asyncio.run(_exercise())


def test_regular_chat_and_voice_scroll_preserved_with_avatar_controls(tmp_path: Path) -> None:
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            h.runtime.services.profile["volume"] = 100
            h.runtime.services.profile["wake_only"] = False

            cfg = h.bridge.get_ws_config()
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            try:
                # 1. Ordinary local chat & streamed LLM chat: no PC controls triggered on avatar
                h.bridge.process_user_message("который час")
                done1 = await wait_for_event(db_ws, lambda m: m["type"] == "chat.done", timeout=3.0)
                assert "Сейчас " in done1["text"] and done1["cancelled"] is False

                async def fake_llm(*_a: Any, **_kw: Any):
                    yield "[emotion:happy] Обычный ответ чата."

                with patch.object(h.runtime.services, "stream", side_effect=fake_llm):
                    h.bridge.process_user_message("расскажи что-нибудь короткое")
                    done2 = await wait_for_event(db_ws, lambda m: m["type"] == "chat.done", timeout=3.0)
                    assert "Обычный ответ чата." in done2["text"] and done2["cancelled"] is False

                av_chat = await drain_json_messages(av_ws, timeout=0.2)
                assert any(m["type"] == "avatar.cue" and m.get("emotion") == "happy" for m in av_chat)
                assert not any(m["type"] == "avatar.overlay" and "controls" in m for m in av_chat)

                # 2. Exact voice scroll with 250 ms slow TTS & 30 background windows
                h.runtime.pipeline.tts = _SlowTTS(delay_s=0.25)
                env = FakeWin32Env(1920, 1080, extra_windows=30)
                desk = build_pkg_fake_desktop(env, pre_register_target=False)
                h.runtime.services.pc.driver_factory = lambda: desk

                ocr_calls = cloud_calls = shot_calls = 0

                async def trap_ocr(*_a: Any, **_kw: Any) -> Any:
                    nonlocal ocr_calls
                    ocr_calls += 1
                    raise AssertionError("OCR must not run on voice scroll")

                async def trap_cloud(*_a: Any, **_kw: Any):
                    nonlocal cloud_calls
                    cloud_calls += 1
                    raise AssertionError("Cloud must not run on voice scroll")
                    yield ""

                def trap_shot(*_a: Any, **_kw: Any) -> Any:
                    nonlocal shot_calls
                    shot_calls += 1
                    raise AssertionError("Screenshot must not run on voice scroll")

                h.runtime.services.cloud = CloudSession(stream_fn=trap_cloud)
                assert h.bridge.toggle_offline_stt(True) is True
                await drain_json_messages(av_ws, timeout=0.15)
                await drain_json_messages(db_ws, timeout=0.15)

                ns_scroll_first: list[int] = []
                with (
                    patch.object(attachments, "_ocr", side_effect=trap_ocr),
                    patch.object(attachments, "screenshot", side_effect=trap_shot),
                    patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
                ):
                    for _ in range(5):
                        env.reset_counters()
                        t0 = time.perf_counter_ns()
                        h.runtime.loop.call_soon_threadsafe(
                            h.runtime.handle, {"type": "speech", "text": "Астра, ПК, прокрути вниз"}, b""
                        )
                        done_s = await wait_for_event(db_ws, lambda m: m["type"] == "chat.done", timeout=4.0)
                        assert done_s["text"] == "Готово."
                        assert env.first_send_ns is not None
                        dt_ns = env.first_send_ns - t0
                        assert dt_ns < 150_000_000, f"Voice scroll waited for TTS: {dt_ns / 1e6:.2f} ms"
                        assert env.syscalls.get("EnumWindows", 0) == 0
                        assert env.foreign_window_inputs == 0
                        ns_scroll_first.append(dt_ns)

                av_scroll = await drain_json_messages(av_ws, timeout=0.25)
                active_scroll = [
                    m["controls"]["active"]
                    for m in av_scroll
                    if m["type"] == "avatar.overlay" and "active" in m.get("controls", {})
                ]
                assert active_scroll == [True, False] * 5
                assert ocr_calls == 0 and cloud_calls == 0 and shot_calls == 0
                assert h.bridge.toggle_offline_stt(False) is True
                print(f"\n[METRIC] voice_scroll_with_avatar_controls_to_send_input: {json.dumps(_stats_ns(ns_scroll_first))}")
            finally:
                await av_ws.close()
                await db_ws.close()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# Group 6: Reproducible defect regressions (assert expected correct behavior!)
# ---------------------------------------------------------------------------

def test_defect_portable_core_avatar_only_without_dashboard_receives_mic_level_and_speech_start(tmp_path: Path) -> None:
    """Reproduces PortableCore defect (app/portable_core.py:274,287):
    when ONLY the avatar WS client is connected (dashboard closed/hidden) and live_vosk=False,
    PortableCore._capture suppresses BOTH mic.level (avatar sound wave dead) AND speech.start
    (voice onset does not stop active PC task).
    """
    vad_prob = [0.05]

    class _FakeAudioStream:
        def __init__(self) -> None:
            self._phase = 0

        def __enter__(self) -> "_FakeAudioStream":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def read(self, frames: int) -> tuple[bytes, bool]:
            # Synthetic 440 Hz tone (pure memory, zero OS audio hardware)
            time.sleep(0.015)
            idx = np.arange(self._phase, self._phase + frames, dtype=np.float32)
            self._phase += frames
            pcm = (np.sin(2.0 * math.pi * 440.0 * idx / 16000.0) * 12000.0).astype("<i2")
            return pcm.tobytes(), False

    class _FakeVadSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def run(self, _out: Any, feeds: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
            return np.array([[vad_prob[0]]], dtype=np.float32), feeds["state"]

    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win, use_mock_capture=False) as h:
            assert h.bridge is not None and h.runtime is not None
            h.runtime.core.live_vosk = False

            speech_start_seen = threading.Event()
            orig_handle = h.runtime.handle

            def spy_handle(msg: dict[str, Any], pcm: bytes) -> None:
                if msg.get("type") == "speech.start":
                    speech_start_seen.set()
                orig_handle(msg, pcm)

            cfg = h.bridge.get_ws_config()
            # Connect ONLY avatar (no dashboard WS client!)
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            try:
                with (
                    # PortableCore.open bound the callback before this test started.
                    patch.object(h.runtime.core, "_handler", side_effect=spy_handle),
                    patch.object(portable_core, "_wasapi", side_effect=lambda *_a, **_kw: _FakeAudioStream()),
                    patch("onnxruntime.InferenceSession", _FakeVadSession),
                ):
                    assert h.bridge.toggle_offline_stt(True) is True
                    # Wait > 350 ms for >= 2 level ticks (125 ms interval)
                    await asyncio.sleep(0.38)
                    # Now simulate speech onset (VAD=0.95)
                    vad_prob[0] = 0.95
                    await asyncio.sleep(0.18)
                    assert h.bridge.toggle_offline_stt(False) is True

                av_msgs = await drain_json_messages(av_ws, timeout=0.2)
                level_msgs = [
                    m for m in av_msgs
                    if m["type"] == "avatar.overlay" and "level" in m.get("controls", {})
                ]
                assert len(level_msgs) > 0, (
                    "DEFECT (app/portable_core.py:287): mic.level is never emitted when only the avatar "
                    "WebSocket client is connected (self._clients['dashboard'] is empty), leaving the "
                    "avatar sound wave flat at 0."
                )
                assert speech_start_seen.is_set(), (
                    "DEFECT (app/portable_core.py:274): speech.start is never emitted when only the avatar "
                    "WebSocket client is connected and live_vosk=False, so speech onset fails to stop PCControl."
                )
            finally:
                await av_ws.close()

    asyncio.run(_exercise())


def test_defect_rust_core_emits_mic_level_and_speech_start() -> None:
    """Static check on native Rust architecture (core/src/audio_engine.rs + app/runtime.py):
    when running on native astra_core v1, mic.level and speech.start must be produced so
    the avatar wave animates and speech onset stops active PC control consistently with PortableCore.
    """
    audio_rs = (REPO_ROOT / "core" / "src" / "audio_engine.rs").read_text(encoding="utf-8")
    runtime_py = (REPO_ROOT / "app" / "runtime.py").read_text(encoding="utf-8")

    has_native_mic_level = ("mic.level" in audio_rs) or ("get_audio_level" in runtime_py)
    has_native_speech_start = "speech.start" in audio_rs
    assert has_native_mic_level, (
        "DEFECT (core/src/audio_engine.rs & app/runtime.py): native Rust core never emits mic.level "
        "(and Runtime does not poll get_audio_level()), so avatar.overlay controls.level is dead in native mode."
    )
    assert has_native_speech_start, (
        "DEFECT (core/src/audio_engine.rs): native Rust core never emits speech.start, "
        "so speech onset during silent PC execution (epoch == 0) cannot trigger PCControl.stop()."
    )


def test_defect_pipeline_wake_only_mic_off_during_stt_must_not_send_mic_true(tmp_path: Path) -> None:
    """Reproduces app/pipeline.py:364 defect:
    if the user turns the microphone OFF while STT is transcribing a non-wake utterance under wake_only=True,
    Pipeline.run unconditionally emits mic.state(running=True, message='Жду обращения по имени'),
    which mirrors avatar.overlay(controls={'mic': True}) while the microphone is actually OFF!
    """
    async def _exercise() -> None:
        stt_entered = asyncio.Event()
        stt_release = asyncio.Event()
        stt = _ControlledSTT(text="просто фоновая фраза без имени", gate=stt_release, on_enter=stt_entered)

        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win, stt=stt) as h:
            assert h.bridge is not None and h.runtime is not None
            h.runtime.services.profile["wake_only"] = True
            cfg = h.bridge.get_ws_config()
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            try:
                assert h.bridge.toggle_offline_stt(True) is True
                await wait_for_event(
                    av_ws, lambda m: m.get("controls") == {"mic": True}, timeout=2.0
                )

                # Call Pipeline.run directly with pcm (same path as buffered STT turn)
                turn_task = asyncio.create_task(
                    h.runtime.pipeline.run(
                        "wake-off-1",
                        1,
                        pcm=b"\x00\x01" * 160,
                        mode="chat",
                        voice="xenia",
                    )
                )
                await asyncio.wait_for(stt_entered.wait(), timeout=2.0)

                # User clicks Stop Microphone while STT is still running
                assert h.bridge.toggle_offline_stt(False) is True
                assert h.runtime.core.capture_running() is False

                # Release STT returning a non-wake phrase
                stt_release.set()
                with suppress(asyncio.CancelledError):
                    await turn_task

                tail = await drain_json_messages(av_ws, timeout=0.25)
                mic_seq = [
                    m["controls"]["mic"]
                    for m in tail
                    if m["type"] == "avatar.overlay" and "mic" in m.get("controls", {})
                ]
                assert mic_seq and mic_seq[-1] is False, (
                    f"DEFECT (app/pipeline.py:364): after user disabled microphone during STT under "
                    f"wake_only=True, avatar received trailing controls.mic sequence {mic_seq!r} "
                    f"while capture_running() is {h.runtime.core.capture_running()}."
                )
            finally:
                await av_ws.close()

    asyncio.run(_exercise())


def test_defect_bridge_attach_windows_after_start_enables_avatar_controls(tmp_path: Path) -> None:
    """Reproduces app/bridge.py:118-137 vs 519 defect:
    attach_windows() is documented for delayed window initialization, yet calling it after
    start_background_workers() leaves runtime.pipeline.avatar_controls=False and show_review=None.
    """
    with LiveTestHarness(tmp_path, avatar_win=None, dashboard_win=None) as h:
        assert h.bridge is not None and h.runtime is not None
        assert h.runtime.pipeline.avatar_controls is False

        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        h.bridge.attach_windows(avatar_win, dash_win)

        assert h.runtime.pipeline.avatar_controls is True, (
            "DEFECT (app/bridge.py:118-137): attach_windows() after start_background_workers() "
            "does not update runtime.pipeline.avatar_controls (remains False)."
        )
        assert h.runtime.services.pc.show_review is not None, (
            "DEFECT (app/bridge.py:118-137): attach_windows() after start_background_workers() "
            "does not bind runtime.services.pc.show_review."
        )
