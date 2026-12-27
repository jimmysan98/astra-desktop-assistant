"""Streaming integration with safe fake output and no desktop actions."""
import asyncio
import json
from pathlib import Path
import sys
import threading
from unittest.mock import AsyncMock, Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.pipeline import Pipeline, local_action


def engine():
    core = Mock()
    core.write_pcm.return_value = True
    stt = Mock(transcribe=AsyncMock(return_value="Астра, поставь громкость на тридцать пять процентов"))
    memory = Mock(search=AsyncMock(return_value=["память"]), add=AsyncMock())
    return Pipeline(core, stt, Mock(), Mock(), memory)


def events(p):
    return [json.loads(c.args[0]) for c in p.core.publish.call_args_list]


def test_core_fast_path_uses_russian_parser_once():
    p = engine()
    async def speak(text, emotion, voice):
        assert (text, emotion) == ("Готово.", "neutral")
        yield PcmChunk(b"\0" * 2000, 24000)
    p.tts.synthesize_stream = speak
    t = asyncio.run(p.run("a", 11, pcm=b"\1\2" * 32, vad_ms=160))
    assert t.status == "ok" and t.llm_ttft_ms is None and t.total_ms >= 160
    assert min(t.fast_path_ms, t.tts_ttfa_ms, t.stt_ms) >= 0
    p.llm.stream.assert_not_called()
    p.memory.add.assert_not_called()
    p.core.set_volume.assert_called_once_with(35)
    assert [len(c.args[1]) for c in p.core.write_pcm.call_args_list] == [960, 960, 80]
    assert local_action("не ставь громкость на 50", p.core) is None
    p.core.set_volume.assert_called_once_with(35)


def test_overlap_cues_memory_and_timings():
    p = engine()
    first = asyncio.Event()
    async def language(text, mode, context):
        assert context == ["память"]
        yield "[emot"
        yield "ion:happy]Привет![gest"
        await asyncio.wait_for(first.wait(), 1)
        yield "ure:wave] Как дела?"
    spoken = []
    async def speak(text, emotion, voice):
        spoken.append((text, emotion))
        first.set()
        yield PcmChunk(b"\1\2", 16000)
    p.llm.stream = language
    p.tts.synthesize_stream = speak
    t = asyncio.run(p.run("b", 2, text="Скажи привет", mode="game"))
    assert t.status == "ok" and t.total_ms >= t.llm_ttft_ms >= 0
    assert spoken == [("Привет!", "happy"), ("Как дела?", "happy")]
    assert events(p)[-1]["text"] == "Привет! Как дела?"
    assert any(e.get("gesture") == "wave" for e in events(p))
    p.memory.add.assert_awaited_once_with("Пользователь: Скажи привет\nАстра: Привет! Как дела?", "game")


def test_baya_prepares_next_clause_during_playback_in_order():
    p = engine()
    playing = threading.Event()
    next_ready = threading.Event()
    overlap = []

    async def speak(text, emotion, voice):
        assert voice == "baya"
        if text == "Первая.":
            yield PcmChunk(b"\x01" * 1920, 24000)
        else:
            assert text == "Вторая."
            assert await asyncio.to_thread(playing.wait, 2)
            next_ready.set()
            yield PcmChunk(b"\x02" * 960, 24000)

    def write(epoch, block, rate):
        if not playing.is_set():
            playing.set()
            overlap.append(next_ready.wait(2))
        return True

    p.tts.synthesize_stream = speak
    p.core.write_pcm.side_effect = write
    t = asyncio.run(p.run("baya", 1, text="Первая. Вторая.", voice="baya", speak_only=True))
    assert t.status == "ok" and overlap == [True]
    assert [c.args[1] for c in p.core.write_pcm.call_args_list] == [
        b"\x01" * 960, b"\x01" * 960, b"\x02" * 960,
    ]


@pytest.mark.parametrize("failure", ["cancel", "device", "synthesis"])
def test_local_buffer_closes_on_interruption_without_hanging(failure):
    p = engine()
    closed = []
    text = "Длинная фраза. " * 12

    async def speak(*_):
        try:
            if failure == "synthesis":
                yield PcmChunk(bytes(960), 24000)
                raise RuntimeError("synthesis failed")
            # More than the buffer holds. Playback must interrupt the blocked writer.
            yield PcmChunk(bytes(960 * 200), 24000)
            closed.append("exhausted")
        finally:
            closed.append("closed")

    p.tts.synthesize_stream = speak
    if failure == "device":
        p.core.write_pcm.side_effect = OSError("device failed")
    elif failure == "cancel":
        p.core.write_pcm.return_value = False

    async def run():
        async with asyncio.timeout(3):
            turn = p.run("failure", 2, text=text, voice="baya", speak_only=True)
            if failure == "cancel":
                with pytest.raises(asyncio.CancelledError):
                    await turn
            else:
                t = await turn
                assert t.status == ("partial_audio" if failure == "synthesis" else "text_only")
                assert events(p)[-1]["text"] == text.strip()
        assert closed == ["closed"]

    asyncio.run(run())
    assert p.core.write_pcm.call_count == 1
    p.core.cancel_playback.assert_called_once_with(2)


@pytest.mark.parametrize("mode", ["preview", "early", "partial"])
def test_cloud_error_never_repeats_audio(mode):
    p = engine()
    calls = []
    async def speak(text, emotion, voice):
        calls.append(voice)
        if voice == "xenia" or mode == "partial":
            yield PcmChunk(b"\1\2", 24000)
        if voice != "xenia":
            raise OSError("no connectivity")
    p.tts.synthesize_stream = speak
    cloud = "fish:" + "a"*32
    t = asyncio.run(p.run("c", 3, text="Который час?", voice=cloud, speak_only=mode=="preview"))
    assert calls == ([cloud, "xenia"] if mode=="early" else [cloud])
    assert p.core.write_pcm.call_count == int(mode != "preview")
    assert any(e["type"] == "warning" for e in events(p))
    assert t.status == {"preview": "text_only", "early": "ok", "partial": "partial_audio"}[mode]


def test_epoch_cancel_interrupts_stream():
    p = engine()
    p.core.write_pcm.return_value = False
    async def speak(*_):
        yield PcmChunk(b"\1\2" * 2048, 24000)
        raise AssertionError("cancelled stream should be closed")
    p.tts.synthesize_stream = speak
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(p.run("d", 5, text="проверка", speak_only=True))
    assert p.core.write_pcm.call_count == 1
    p.core.cancel_playback.assert_called_once_with(5)
    assert events(p)[-1]["cancelled"] is True

@pytest.mark.parametrize("quiet", [False, True])
def test_silero_vad_to_vosk_with_recorded_pcm(monkeypatch, quiet):
    # Inject an input stream in memory. No capture or output device is opened.
    import io
    from astra_assistant.app import portable_core
    from astra_assistant.app.config import RESOURCES_DIR
    from astra_assistant.app.providers.stt import SpeechRecognizer, _resample
    from astra_assistant.app.providers.tts import _decode_mp3
    from contextlib import nullcontext
    monkeypatch.setenv("ASTRA_STT", "vosk")
    monkeypatch.setenv("ASTRA_VOSK_MODEL", str(RESOURCES_DIR / "vosk/vosk-model-small-ru-0.22"))

    async def run():
        async def audio():
            yield (RESOURCES_DIR / "voices/jarvis-remaster/ru/greet_day.mp3").read_bytes()
        pcm = b"".join([c.pcm async for c in _decode_mp3(audio())])
        samples = _resample(pcm, 24000)
        if quiet:
            import numpy as np
            signal = np.frombuffer(samples, '<i2').astype(float)
            samples = (signal * 30. / np.sqrt(np.mean(signal**2))).round().astype('<i2').tobytes()
        source = io.BytesIO(bytes(16000) + samples + bytes(48000))
        core = portable_core.PortableCore()
        core._loop = asyncio.get_running_loop()
        segments = []
        core._handler = lambda event, data: segments.append((event, data))

        class Input:
            def read(self, count):
                buf = source.read(count*2)
                if len(buf) < count*2:
                    core._stop.set()
                return buf.ljust(count*2, b"\0"), False

        def fake(direction, rate):
            assert direction == "input" and rate == 16000
            return nullcontext(Input())

        monkeypatch.setattr(portable_core, "_wasapi", fake)
        core.configure_capture(str(RESOURCES_DIR / "silero/silero_vad.onnx"))
        assert await asyncio.to_thread(core.start_audio_capture)
        await asyncio.to_thread(core._input.join, 10)
        assert not core.capture_running() and not core.audio_error()
        assert segments and len(segments) % 2 == 0
        assert all(e["type"] == "speech.start" and not buf for e,buf in segments[::2])
        assert all(e["type"] == "speech" and len(buf) > 9600 for e,buf in segments[1::2])
        assert "добрый день" in await SpeechRecognizer().transcribe(b"".join(buf for _,buf in segments))
    asyncio.run(run())
