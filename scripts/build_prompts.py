"""Build the tiny offline PCM phrase bank with the shipped Silero checkpoint."""
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(ASTRA_TTS="silero", ASTRA_DEVICE="cpu", ASTRA_OFFLINE="1", ASTRA_TORCH_THREADS="2")
from app.providers.tts import SpeechSynthesizer
from app.voice_access import LOCAL, PROMPTS


async def main():
    model = SpeechSynthesizer()
    folder = ROOT / "resources" / "prompts"
    folder.mkdir(exist_ok=True)
    for voice in LOCAL[1:]:
        for text, name in PROMPTS.items():
            pcm = bytearray()
            async for part in model.synthesize_stream(text, "neutral", voice):
                assert part.sample_rate == 24000
                pcm.extend(part.pcm)
            assert pcm and any(pcm) and len(pcm) < 240000
            (folder / f"{voice}-{name}.pcm").write_bytes(pcm)
        print(voice, "ok", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
