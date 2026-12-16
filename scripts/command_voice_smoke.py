"""Local Silero -> Vosk -> launch reply. No microphone, speaker, network or real actions."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0", ASTRA_TTS="silero",
                  ASTRA_STT="vosk", ASTRA_DEVICE="cpu", ASTRA_TORCH_THREADS="2")
from app.assistant_services import AssistantServices
from app.pipeline import Pipeline
from app.providers.stt import SpeechRecognizer, _resample
from app.providers.tts import SpeechSynthesizer
from app.voice_access import VoiceRouter


async def main():
    import vosk
    vosk.SetLogLevel(-1)
    stt = SpeechRecognizer()
    tts = SpeechSynthesizer()
    with tempfile.TemporaryDirectory() as tmp:
        services = AssistantServices(tmp)
        core, events, order, audio = Mock(), [], [], bytearray()
        core.capture_running.return_value = True
        core.publish.side_effect = lambda message: events.append(json.loads(message))
        core.write_pcm.side_effect = lambda epoch, block, rate: audio.extend(block) is None
        core.drain_playback.side_effect = lambda epoch: order.append("drain") is None
        pipe = Pipeline(core, stt, VoiceRouter(tts, Mock()), Mock(), Mock(), services=services)
        with patch("os.startfile", side_effect=lambda _: order.append("launch"), create=True) as launch:
            for phrase in ("Хочу играть.", "Астра, хочу играть!"):
                chunks = [c async for c in tts.synthesize_stream(phrase, "neutral", "aidar")]
                samples = _resample(b"".join(c.pcm for c in chunks), chunks[0].sample_rate)
                text = await stt.transcribe(samples, 16000)
                print(f"Vosk {phrase!r} -> {text!r}", flush=True)
                if phrase.startswith("Хочу"):
                    assert text == "хочу играть" and not services.accepts_speech(text)
                    try:
                        await pipe.run("unaddressed", 1, pcm=samples, voice="xenia")
                    except asyncio.CancelledError:
                        pass
                    assert events[-1].get("cancelled") and not audio
                    launch.assert_not_called()
                    continue
                assert services.accepts_speech(text)
                result = await pipe.run("offline", 2, pcm=samples, voice="xenia")
                assert result.status == "ok" and order == ["drain", "launch"], (order, events)
                assert events[-1]["text"] == "Сейчас открою игру." and audio and any(audio)
                launch.assert_called_once_with("steam://rungameid/570")
                print(f"Silero {events[-1]['text']!r} · {len(audio) / 48000:.2f}s · launch mocked", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
