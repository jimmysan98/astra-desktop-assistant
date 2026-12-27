"""Native capture configuration, without ever opening a real input stream."""
from concurrent.futures import Future
import threading
from unittest.mock import Mock

import pytest

from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.desktop_api import DesktopAPI
from astra_assistant.app import live_stt
from astra_assistant.app.runtime import Runtime

FIFINE = "Microphone (fifine Microphone)"
DEFAULT = "Микрофон (2- Fuxi-H3 )"


class Native:
    def __init__(self):
        self.names = [FIFINE, DEFAULT]
        self.current = self.configured = self.reject = ""
        self.actions = []

    def audio_inputs(self):
        return list(self.names), DEFAULT

    def audio_input_info(self, name):
        if name and name not in self.names:
            raise RuntimeError("disconnected")
        return name or DEFAULT, 48000, 2

    def active_input(self):
        return self.current

    def capture_running(self):
        return bool(self.current)

    def configure_capture(self, model, wake, name):
        assert not self.current
        self.configured = name
        self.actions.append(("configure", name))

    def start_audio_capture(self):
        name = self.configured or DEFAULT
        if name == self.reject or name not in self.names:
            return False
        self.current = name
        return True

    def stop_audio_capture(self):
        self.actions.append(("stop", self.current))
        self.current = ""

    def audio_error(self):
        return ""


@pytest.fixture
def mic(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    monkeypatch.setenv("ORT_DYLIB_PATH", "synthetic")
    rt = Runtime.__new__(Runtime)
    rt.native = rt.core = Native()
    rt.services = AssistantServices(tmp_path)
    rt.capture_error = ""
    rt.capture_lock = threading.RLock()
    rt._closing, rt.exit = threading.Event(), threading.Event()
    rt.thread = Mock(is_alive=lambda: True)
    rt.started = Future()
    rt.started.set_result(None)
    rt.loop = Mock(is_closed=lambda: False)
    rt._listening_generation, rt._speech_turn = 0, None
    rt.pipeline, rt.cancel_dialogue = Mock(), Mock()
    api = DesktopAPI()
    api._runtime = rt
    return api, rt


def test_native_default_and_exact_saved_input(mic, tmp_path):
    api, rt = mic
    state = api.get_audio_input_state(True)
    assert state["native"] and state["available"] and not state["running"]
    assert state["default"] == state["active"] == DEFAULT
    assert state["devices"] == [FIFINE, DEFAULT]
    assert api.save_profile(dict(rt.services.profile, microphone=FIFINE)) == {"ok": True}
    assert not rt.core.actions
    rt.services = AssistantServices(tmp_path)
    assert rt.capture(True)
    assert api.get_audio_input_state()["active"] == FIFINE
    assert rt.core.actions == [("configure", FIFINE)]
    assert api.save_profile(dict(rt.services.profile, microphone="")) == {"ok": True}
    assert rt.core.actions[-2:] == [("stop", FIFINE), ("configure", "")]
    assert rt.core.current == DEFAULT
    rt.cancel_dialogue.assert_called_once()


def test_native_device_disconnected_never_falls_back(mic):
    api, rt = mic
    assert api.save_profile(dict(rt.services.profile, microphone=FIFINE)) == {"ok": True}
    rt.core.names.remove(FIFINE)
    state = api.get_audio_input_state(True)
    assert state["selected"] == FIFINE and state["active"] == ""
    assert not rt.capture(True) and not rt.core.capture_running()
    assert rt.core.actions == [("configure", FIFINE)]
    rt.core.names.append(FIFINE)
    assert rt.capture(True) and rt.core.current == FIFINE


@pytest.mark.parametrize("fault", ["preflight", "missing", "open", "persist"])
def test_native_hot_switch_is_transactional(mic, monkeypatch, fault):
    api, rt = mic
    assert rt.capture(True)
    if fault == "missing":
        rt.core.names.remove(FIFINE)
    if fault == "preflight":
        rt.core.audio_input_info = Mock(side_effect=RuntimeError("test"))
    if fault == "open":
        rt.core.reject = FIFINE
    if fault == "persist":
        monkeypatch.setattr(rt.services, "save", Mock(side_effect=OSError("test")))
    assert "error" in api.save_profile(dict(rt.services.profile, microphone=FIFINE))
    assert rt.core.current == DEFAULT and rt.services.profile["microphone"] == ""
    if fault in {"preflight", "missing"}:
        assert rt.core.actions == [("configure", "")]
    else:
        assert rt.core.actions[-1] == ("configure", "")


def test_native_legacy_api_is_explicit_about_limited_support(mic):
    api, rt = mic
    rt.core.audio_inputs = None
    rt.core.configure_capture = Mock()
    assert api.get_audio_input_state()["available"] is False
    assert api.get_microphones() == []
    assert "обновите" in api.save_profile(dict(rt.services.profile, microphone=FIFINE))["error"]
    assert rt.capture(True)
    assert len(rt.core.configure_capture.call_args.args) == 2


@pytest.mark.parametrize("vosk", [True, False])
def test_streaming_only_enabled_for_local_vosk(mic, monkeypatch, vosk):
    _, rt = mic
    rt.core.LIVE_STT = True
    rt.core.configure_capture = Mock()
    monkeypatch.setattr(live_stt, "use_live_vosk", lambda: vosk)
    rt._listening_generation = 9
    assert rt.capture(True)
    assert rt.core.configure_capture.call_args.args[2:] == ("", 9)
    assert rt._streaming_stt is vosk


@pytest.mark.parametrize("invalid", ["gap", "duplicate", "different", "odd", "oversize"])
def test_native_transcript_requires_matching_unbroken_prefix(monkeypatch, invalid):
    worker = Mock()
    monkeypatch.setattr(live_stt, "LiveVosk", lambda: worker)
    speech = live_stt.NativeSpeech()
    chunk = bytes(4096)
    speech.feed(0, chunk)
    if invalid == "gap":
        speech.feed(8192, chunk)
    elif invalid == "duplicate":
        speech.feed(0, chunk)
    elif invalid == "odd":
        speech.feed(4096, b"!")
    elif invalid == "oversize":
        speech.feed(4096, bytes(650 * 1024))
    else:
        chunk = b"!" * 4096
    assert speech.finish(chunk * 3) is None
    assert not speech.prefix
    assert not any(c.kwargs.get("final") for c in worker.feed.call_args_list)


def test_partial_audio_never_reaches_websocket_or_starts_a_command(mic, monkeypatch):
    _, rt = mic
    rt._native_speech = None
    rt._listening_generation = 8
    rt.core.current = FIFINE
    worker = Mock()
    monkeypatch.setattr(live_stt, "LiveVosk", lambda: worker)
    message = dict(type="mic.level", level=.25, speech=True, stream_id=8, offset=0)
    partial = b"z" * 4096
    rt.handle(dict(message, stream_id=7), partial)
    assert rt._native_speech is None
    rt.handle(message, partial)
    rt.pipeline.emit.assert_called_once_with("mic.level", level=.25, speech=True)
    assert bytes(rt._native_speech.prefix) == partial
    pcm = partial + bytes(1024)
    assert rt._native_speech.finish(pcm) is worker.feed.return_value
    worker.feed.assert_called_with(pcm, final=True)
    assert not rt._native_speech.prefix
    rt._recognition = None
    rt._stop_listening(None)
    assert rt._native_speech is None
    rt.loop.run_in_executor.assert_called_once()


def test_output_and_stale_input_errors_keep_the_current_capture(mic):
    _, rt = mic
    rt._listening_generation = 7
    rt._recognition = None
    rt._native_speech = worker = Mock()
    rt.handle(dict(type="audio.error", source="playback", message="output failed"), b"")
    rt.handle(dict(type="audio.error", stream_id=6, source="capture", message="stale"), b"")
    rt.pipeline.emit.assert_called_once_with("warning", message="output failed")
    assert rt._listening_generation == 7 and rt._native_speech is worker
    rt.handle(dict(type="audio.error", stream_id=7, source="capture", message="disconnected"), b"")
    assert rt._listening_generation == 8 and rt._native_speech is None
    rt.pipeline.emit.assert_any_call("mic.state", message="Микрофон отключён", running=False)
    rt.loop.run_in_executor.assert_called_once_with(None, worker.close)


@pytest.mark.parametrize("kind", ["mic.level", "speech"])
def test_speculative_worker_failure_preserves_buffered_recognition(mic, kind):
    _, rt = mic
    worker = rt._native_speech = Mock()
    worker.feed.side_effect = worker.finish.side_effect = RuntimeError("worker unavailable")
    msg = dict(type=kind, stream_id=0, offset=0)
    assert rt._feed_live_speech(kind, msg, bytes(4096)) == msg
    assert rt._native_speech is None
    rt.loop.run_in_executor.assert_called_once_with(None, worker.close)
