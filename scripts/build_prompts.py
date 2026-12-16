"""Build the tiny offline PCM phrase bank with the shipped Silero checkpoint."""
import asyncio
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(ASTRA_TTS="silero", ASTRA_DEVICE="cpu", ASTRA_OFFLINE="1", ASTRA_TORCH_THREADS="2")
from app.providers.tts import SpeechSynthesizer
from app.voice_access import LOCAL, PROMPTS


async def main(missing_only=False):
    model = SpeechSynthesizer()
    folder = ROOT / "resources" / "prompts"
    folder.mkdir(exist_ok=True)
    for voice in LOCAL[1:]:
        for text, name in PROMPTS.items():
            target = folder / f"{voice}-{name}.pcm"
            if missing_only and target.is_file():
                continue
            pcm = bytearray()
            async for part in model.synthesize_stream(text, "neutral", voice):
                assert part.sample_rate == 24000
                pcm.extend(part.pcm)
            assert pcm and any(pcm) and len(pcm) < 240000
            target.write_bytes(pcm)
        print(voice, "ok", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--missing-only", action="store_true", help="Keep existing local recordings")
    asyncio.run(main(parser.parse_args().missing_only))
