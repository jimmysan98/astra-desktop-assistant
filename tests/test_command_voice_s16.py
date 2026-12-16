"""Offline command runs using the actual voice pipeline and a fake WASAPI stream."""
import asyncio
from concurrent.futures import Future
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astra_assistant.app import assistant_services as desk, portable_core, voice_access
from astra_assistant.app.config import config
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.desktop_api import DesktopAPI
from astra_assistant.app.pipeline import Pipeline
from astra_assistant.app.runtime import Runtime


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    monkeypatch.setenv("ASTRA_ALLOW_CLOUD", "0")
    h = SimpleNamespace(trace=[], events=[], services=desk.AssistantServices(tmp_path))
    h.stream = Mock(samplerate=24000)
    h.stream.write.side_effect = lambda _: h.trace.append("pcm")
    h.stream.stop.side_effect = lambda: h.trace.append("drained")
    monkeypatch.setattr(portable_core, "_wasapi", lambda direction, rate: h.stream)
    h.launch = Mock(side_effect=lambda path: h.trace.append(("launch", path)))
    monkeypatch.setattr(desk.os, "startfile", h.launch, raising=False)
    h.core = portable_core.PortableCore()
    h.core.capture_running = lambda: True
    h.core.publish = lambda raw: h.events.append(json.loads(raw))
    h.stt = SimpleNamespace(transcribe=AsyncMock(return_value="Астра, хочу играть!"))

    async def synthesize(text, emotion, voice):
        h.trace.append((voice, text))
        yield PcmChunk(b"\x02\0" * 960, 24000)

    h.tts = SimpleNamespace(synthesize_stream=synthesize)
    h.pipe = Pipeline(h.core, h.stt, h.tts, Mock(), Mock(), fast_path=h.services.action, services=h.services)
    h.run = lambda **kw: h.pipe.run("turn", h.core.begin_playback(), **kw)
    return h


@pytest.mark.parametrize("spoken", ["Астра, хочу играть!", "Хочу играть, Астра", "астра хочу играть"])
@pytest.mark.parametrize("wake_only", [True, False])
def test_wake_launch_after_pcm_not_before(harness, spoken, wake_only):
    h = harness
    h.services.save(profile=dict(desk.DEFAULT, wake_only=wake_only))
    h.stt.transcribe.return_value = spoken
    result = asyncio.run(h.run(pcm=b"\1\0" * 160, voice="xenia"))
    assert result.status == "ok"
    assert h.trace == [("xenia", "Сейчас открою игру."), "pcm", "pcm", "drained",
                       ("launch", "steam://rungameid/570")]
    assert h.events[-1]["type"] == "chat.done" and h.events[-1]["text"] == "Сейчас открою игру."
    assert any(m["type"] == "avatar.cue" for m in h.events)
    h.pipe.llm.stream.assert_not_called()


@pytest.mark.parametrize("spoken", ["хочу играть", "Джарвис, хочу играть", "Астра, хочу играть"])
@pytest.mark.parametrize("wake_only", [True, False])
def test_spoken_launch_requires_selected_name_even_in_free_chat(harness, spoken, wake_only):
    h = harness
    h.services.save(profile=dict(desk.DEFAULT, wake_name="Белая Звезда", wake_only=wake_only))
    h.stt.transcribe.return_value = spoken
    for args in (dict(pcm=b"\1\0" * 160), dict(text=spoken, recognized_ms=8)):
        try:
            asyncio.run(h.run(**args))
        except asyncio.CancelledError:
            pass
    assert not h.trace
    h.launch.assert_not_called()
    if spoken == "хочу играть":
        h.pipe.llm.stream.assert_not_called()
        assert not any(m["type"] == "chat.user" for m in h.events)


def test_custom_reply_persists_and_only_reply_goes_to_cloud_stub(harness, tmp_path, monkeypatch):
    h = harness
    h.services.save(profile=dict(desk.DEFAULT, wake_name="Белая Звезда", wake_only=True),
                    commands=[dict(desk.EXAMPLE, reply="  Уже открываю!  ")])
    assert desk.AssistantServices(tmp_path).commands["хочу играть"]["reply"] == "Уже открываю!"
    # Fake the provider and access check, never touch credentials or network.
    ref = "a" * 32
    access = Mock()
    access.require.return_value = "test-only"
    provider = Mock(return_value=h.tts)
    monkeypatch.setattr(voice_access, "FishAudio", provider)
    h.pipe.tts = voice_access.VoiceRouter(Mock(), access)
    asyncio.run(h.run(text="Белая Звезда, хочу играть", recognized_ms=2, voice="fish:" + ref))
    provider.assert_called_once_with("test-only", ref)
    assert h.trace[0] == (ref, "Уже открываю!")
    assert h.trace[-2:] == ["drained", ("launch", "steam://rungameid/570")]
    h.pipe.llm.stream.assert_not_called()


def test_cloud_failure_falls_back_once_to_local_before_launch(harness):
    h = harness
    async def synthesize(text, emotion, voice):
        h.trace.append(voice)
        if voice.startswith("fish:"):
            raise RuntimeError("mock unavailable")
        yield PcmChunk(bytes(960), 24000)
    h.tts.synthesize_stream = synthesize
    asyncio.run(h.run(text="хочу играть", voice="fish:test"))
    assert h.trace == ["fish:test", "xenia", "pcm", "drained", ("launch", "steam://rungameid/570")]
    assert sum(m["type"] == "warning" for m in h.events) == 1


@pytest.mark.parametrize("change", ["cancel", "epoch", "disable", "target", "thread", "name", "delete"])
def test_while_draining_no_stale_launch(harness, change):
    h = harness
    entered, release = threading.Event(), threading.Event()
    h.stream.stop.side_effect = lambda: (entered.set(), release.wait(3))

    async def run():
        task = asyncio.create_task(h.run(text="Астра, хочу играть", recognized_ms=10))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            h.launch.assert_not_called()
            if change == "cancel":
                task.cancel()
            elif change == "epoch":
                h.core.begin_playback()
            elif change == "thread":
                h.services.reset_thread()
            elif change == "name":
                h.services.save(profile=dict(desk.DEFAULT, wake_name="Луна"))
            elif change == "delete":
                h.services.save(commands=[])
            else:
                row = dict(desk.EXAMPLE, enabled=False) if change == "disable" else dict(desk.EXAMPLE, target="1")
                h.services.save(commands=[row])
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    h.launch.assert_not_called()
    assert h.events[-1]["cancelled"] is True


def test_explicit_silent_and_say_are_not_spoken_twice(harness):
    h = harness
    h.services.save(commands=[dict(desk.EXAMPLE, reply="")])
    asyncio.run(h.run(text="хочу играть"))
    assert h.trace == [("launch", "steam://rungameid/570")]
    h.trace.clear()
    h.services.save(commands=[dict(desk.EXAMPLE, action="say", target="Добрый день!")])
    asyncio.run(h.run(text="хочу играть", voice="aidar"))
    assert h.trace == [("aidar", "Добрый день!"), "pcm", "pcm"]
    h.launch.assert_called_once()


@pytest.mark.parametrize("reply", [True, None, 1, ["text"], "a" * 181, "ok\0", "[gesture:wave]", "a\nb", "..."])
def test_invalid_reply_fails_closed_without_losing_saved_commands(harness, reply):
    with pytest.raises(ValueError):
        harness.services.save(commands=[dict(desk.EXAMPLE, reply=reply)])
    assert harness.services.commands["хочу играть"] == desk.EXAMPLE


def test_offline_target_not_announced_as_success(harness):
    h = harness
    h.services.save(commands=[dict(desk.EXAMPLE, action="url", target="https://example.org/")])
    asyncio.run(h.run(text="Астра, хочу играть"))
    h.launch.assert_not_called()
    assert "автономном" in h.trace[0][1]


def test_native_tail_honours_cancellation(harness):
    h = harness
    h.core.drain_playback = None
    h.core.API_VERSION = 1
    h.core.write_pcm = Mock(side_effect=[True, True, False])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(h.run(text="хочу играть"))
    assert h.core.write_pcm.call_args.args == (1, bytes(5760), 24000)
    h.launch.assert_not_called()


def test_muted_profile_keeps_action_and_reports_os_error_in_text(harness):
    h = harness
    h.services.save(profile=dict(desk.DEFAULT, volume=0))
    h.launch.side_effect = OSError("mock")
    asyncio.run(h.run(text="Астра, хочу играть", recognized_ms=3))
    assert not h.trace
    h.launch.assert_called_once_with("steam://rungameid/570")
    assert "Не удалось запустить" in h.events[-1]["text"]


def test_real_runtime_manual_button_selected_voice_does_not_resubmit_phrase(harness, monkeypatch):
    h = harness
    monkeypatch.setattr(config, "voice_id", "aidar")
    async def run():
        rt = Runtime.__new__(Runtime)
        rt.services, rt.core, rt.pipeline = h.services, h.core, h.pipe
        rt.loop, rt.started = asyncio.get_running_loop(), Future()
        rt.started.set_result(True)
        rt._closing, rt.exit = threading.Event(), threading.Event()
        rt.turn = rt.epoch = rt._recognition = rt._output_idle = None
        rt.tasks, rt.native = set(), True
        rt.access = Mock(effective=lambda voice: voice)
        api = DesktopAPI()
        api._runtime = rt
        result = api.run_command("хочу играть", True)
        assert result["ok"] and result["id"] and not h.trace
        await asyncio.sleep(0)
        await rt.turn
        assert h.events[-1]["type"] == "voice.done"
        assert h.events[-1]["id"] == result["id"]
        assert h.trace[0] == ("aidar", "Сейчас открою игру.")
        assert h.trace[-2:] == ["drained", ("launch", "steam://rungameid/570")]
    asyncio.run(run())
