"""Render user-requested listening samples. Never called by live playback."""
import asyncio
import hashlib
import os
from pathlib import Path
import sys
import time
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(ASTRA_ALLOW_CLOUD="0", ASTRA_TTS="silero", ASTRA_DEVICE="cpu",
                  HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("Network calls are disabled during the offline smoke test")


async def main():
    sys.addaudithook(offline)
    from app.providers.tts import SpeechSynthesizer

    tts = SpeechSynthesizer()
    samples = ROOT / "COORDINATION" / "voices"
    samples.mkdir(parents=True, exist_ok=True)
    line = "Привет, я Астра! Давай на минутку отвлечёмся. Хочешь, включу твою любимую музыку?"
    start = time.perf_counter()
    await tts.warmup("xenia")
    print(f"warmup_ms={(time.perf_counter()-start)*1000:.1f}")
    for voice in ("xenia", "baya", "kseniya"):
        started = time.perf_counter()
        pcm = bytearray()
        async for chunk in tts.synthesize_stream(line, "neutral", voice):
            if not pcm:
                print(voice, f"tts_ttfa_ms={(time.perf_counter()-started)*1000:.1f}")
            assert chunk.sample_rate == 24000
            pcm.extend(chunk.pcm)
        assert len(pcm) > 48000 and any(pcm)
        with wave.open(str(samples / f"{voice}.wav"), "wb") as out:
            out.setparams((1, 2, 24000, 0, "NONE", ""))
            out.writeframes(pcm)
        print(f"{len(pcm)/48000:.2f}s {hashlib.sha256(pcm).hexdigest()}")
    for _ in range(5):
        start = time.perf_counter()
        async for chunk in tts.synthesize_stream("Готово.", "neutral", "xenia"):
            print(f"cache_first_pcm_ms={(time.perf_counter()-start)*1000:.3f}")
            break


if __name__ == "__main__":
    asyncio.run(main())
