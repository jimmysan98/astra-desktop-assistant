"""Tests for Neon 4 S1.4 mic selection, audio input state, and LiveVosk status."""
from __future__ import annotations

import sys
import threading
import types
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from astra_assistant.app import assistant_services as desk, live_stt
from astra_assistant.app.desktop_api import DesktopAPI


def _fake_sd(devices, default_input=2, *, with_wasapi=True):
    calls = {"terminate": 0, "initialize": 0}
    hostapis = [{"name": "MME", "devices": [], "default_input_device": -1}]
    if with_wasapi:
        hostapis.append({
            "name": "Windows WASAPI",
            "devices": list(range(len(devices))),
            "default_input_device": default_input,
        })

    mod = types.ModuleType("sounddevice")
    mod.query_hostapis = lambda: hostapis
    mod.query_devices = lambda: devices
    mod._terminate = lambda: calls.__setitem__("terminate", calls["terminate"] + 1)
    mod._initialize = lambda: calls.__setitem__("initialize", calls["initialize"] + 1)
    return mod, calls


@pytest.fixture
def desktop_api(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    bridge = DesktopAPI()
    core = Mock()
    core.capture_running.return_value = False
    core.audio_error.return_value = ""
    core.microphone = ""
    core._out = None
    core._io = threading.Lock()
    bridge._runtime = SimpleNamespace(
        services=desk.AssistantServices(tmp_path),
        native=None,
        capture_lock=threading.RLock(),
        capture_error="",
        core=core,
        capture=Mock(return_value=True),
        cancel_dialogue=Mock(),
    )
    return bridge


def test_wasapi_microphones_lists_fifine_steam_and_default_without_duplicates(desktop_api, monkeypatch):
    devices = [
        {"name": "Microphone (fifine Microphone)", "max_input_channels": 2},
        {"name": "Микрофон (Steam Streaming Microphone)", "max_input_channels": 1},
        {"name": "Микрофон (2- Fuxi-H3 )", "max_input_channels": 2},
        {"name": "Microphone (fifine Microphone)", "max_input_channels": 2},
        {"name": "Speakers (Realtek)", "max_input_channels": 0},
    ]
    fake_sd, calls = _fake_sd(devices, default_input=2)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    mics = desktop_api.get_microphones()
    assert mics == [
        "Microphone (fifine Microphone)",
        "Микрофон (Steam Streaming Microphone)",
        "Микрофон (2- Fuxi-H3 )",
    ]
    assert calls == {"terminate": 0, "initialize": 0}

    state = desktop_api.get_audio_input_state(refresh=True)
    assert calls == {"terminate": 1, "initialize": 1}
    assert state["default"] == "Микрофон (2- Fuxi-H3 )"
    assert state["active"] == "Микрофон (2- Fuxi-H3 )"
    assert state["devices"] == mics
    assert state["available"] is True
    assert state["running"] is False

    # Switching explicitly to Fifine and Steam Streaming preserves exact names
    assert desktop_api.save_profile(dict(desk.DEFAULT, microphone="Microphone (fifine Microphone)"))["ok"]
    assert desktop_api.get_audio_input_state()["active"] == "Microphone (fifine Microphone)"
    assert desktop_api.save_profile(dict(desk.DEFAULT, microphone="Микрофон (Steam Streaming Microphone)"))["ok"]
    assert desktop_api.get_audio_input_state()["selected"] == "Микрофон (Steam Streaming Microphone)"


def test_refresh_skips_portaudio_reinit_when_capture_or_output_active(desktop_api, monkeypatch):
    devices = [{"name": "Microphone (fifine Microphone)", "max_input_channels": 2}]
    fake_sd, calls = _fake_sd(devices, default_input=0)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    desktop_api._runtime.core.capture_running.return_value = True
    desktop_api.get_microphones(refresh=True)
    assert calls == {"terminate": 0, "initialize": 0}

    desktop_api._runtime.core.capture_running.return_value = False
    desktop_api._runtime.core._out = object()
    desktop_api.get_microphones(refresh=True)
    assert calls == {"terminate": 0, "initialize": 0}


def test_missing_wasapi_hostapi_returns_empty_instead_of_stop_iteration(desktop_api, monkeypatch):
    fake_sd, _ = _fake_sd([], with_wasapi=False)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    assert desktop_api.get_microphones() == []
    state = desktop_api.get_audio_input_state()
    assert state["devices"] == []
    assert state["default"] == ""


def test_live_mic_switch_cancels_dialogue_and_does_not_rollback_after_save(desktop_api, monkeypatch):
    devices = [
        {"name": "Microphone (fifine Microphone)", "max_input_channels": 2},
        {"name": "Микрофон (Steam Streaming Microphone)", "max_input_channels": 1},
    ]
    fake_sd, _ = _fake_sd(devices, default_input=0)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    rt = desktop_api._runtime
    rt.core.capture_running.return_value = True
    rt.cancel_dialogue.side_effect = RuntimeError("loop closing")

    res = desktop_api.save_profile(dict(desk.DEFAULT, microphone="Microphone (fifine Microphone)"))
    assert res == {"ok": True}
    assert rt.core.microphone == "Microphone (fifine Microphone)"
    assert rt.services.profile["microphone"] == "Microphone (fifine Microphone)"
    rt.cancel_dialogue.assert_called_once()


def test_desktop_api_safe_when_runtime_or_window_missing():
    api = DesktopAPI()
    api._runtime = None
    api.dashboard_win = None

    assert api.get_avatar() == {"kind": "3d", "custom": False}
    assert "error" in api.get_profile()
    assert api.get_microphones() == []
    assert api.get_audio_input_state()["available"] is False
    assert "error" in api.save_profile(dict(desk.DEFAULT))
    assert api.new_conversation() is False
    assert api.get_commands() == []
    assert "error" in api.run_command("хочу играть")
    assert api.choose_command_file() == ""
    assert api.media_key("toggle") is False
    assert "error" in api.save_commands([])
    assert "error" in api.set_ai_key("openai", "key")
    assert "error" in api.list_models("openai")
    assert "error" in api.get_weather()
    assert api.open_source("https://example.org") is False
    assert "error" in api.mcp_request()


def test_live_vosk_status_invalid_idle_env_missing_model_and_close_safety(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "not-a-number")
    monkeypatch.setattr(live_stt, "resource_path", lambda env_name, rel: tmp_path / "missing-vosk")

    lv = live_stt.LiveVosk()
    try:
        assert lv.timeout == 60
        assert lv.status() == {"state": "idle", "ready": False, "error": ""}

        fut = lv.feed(b"\x00\x00" * 2048, final=True)
        assert fut is not None
        with pytest.raises(FileNotFoundError):
            fut.result(timeout=5)
        st = lv.status()
        assert st["state"] == "error"
        assert st["error"] == "FileNotFoundError"
        assert st["ready"] is False
    finally:
        lv.close()

    assert lv.status() == {"state": "closed", "ready": False, "error": ""}
    assert lv.feed(b"\x00\x00" * 2048, final=True) is None


def test_desktop_api_overlay_state_and_anchor_broadcast(desktop_api):
    from astra_assistant.app.window_manager import WindowManager

    desktop_api.window_manager = WindowManager()
    desktop_api._runtime.pipeline = Mock()

    initial = desktop_api.get_overlay_state()
    assert initial["anchor"] == "free"
    assert initial["pose"] == "standing"

    # Without an active Win32 foreground window loop, overlay.place() stores anchor='window'
    # and defers 'sitting' pose calculation until _update() measures monitor clearance.
    updated = desktop_api.set_avatar_anchor("window", 0.94)
    assert updated["anchor"] == "window"
    assert updated["pose"] in ("standing", "sitting")
    desktop_api._runtime.pipeline.emit.assert_called_once_with(
        "avatar.overlay", anchor="window", pose=updated["pose"], hotkey=updated["hotkey"]
    )

    # Fallback path when WindowManager is absent
    desktop_api.window_manager = None
    fallback = desktop_api.set_avatar_anchor("window")
    assert fallback["anchor"] == "window"
    assert fallback["pose"] == "sitting"

    with pytest.raises(ValueError):
        desktop_api.set_avatar_anchor("invalid")
    with pytest.raises(ValueError):
        desktop_api.set_avatar_anchor("taskbar", 1.5)

