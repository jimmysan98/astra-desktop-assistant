"""Compare residual STT time on identical offline synthetic audio. Never capture or play audio."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from statistics import median
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0", ASTRA_TTS="silero", ASTRA_STT="vosk",
                  ASTRA_DEVICE="cpu", ASTRA_TORCH_THREADS="2", OMP_NUM_THREADS="2")

from app.live_stt import NativeSpeech
from app.providers.stt import SpeechRecognizer, _resample
from app.providers.tts import SpeechSynthesizer


def run(*, commands=False):
    import torch
    import vosk
    vosk.SetLogLevel(-1)
    torch.manual_seed(271)
    phrases = ["Астра, посмотри.", "Астра, нажми ввод.", "Астра, открой блокнот.",
               "Астра, посмотри, что тут написано. Я это выделил."]
    if commands:
        phrases = [
            "Астра, нажми клавишу энтер.", "Астра, нажми энтер.", "Астра, нажми клавишу ввод.",
            "Астра, нажми левую кнопку мыши.", "Астра, нажми правую кнопку мыши.",
            "Астра, кликни по центру окна.", "Астра, ты можешь управлять мышкой и клавиатурой?",
            "Астра, напиши сообщение я скоро буду.", "Астра, отправь черновик.",
            "Астра, стоп.",
        ]
    tts = SpeechSynthesizer()
    buffered = SpeechRecognizer()
    streaming = NativeSpeech()
    results = []
    try:
        for voice in ("aidar", "xenia"):
            for phrase in phrases:
                samples, rate = tts._synthesize("silero", phrase, "neutral", voice)
                # 300 ms of pre-roll, then a complete VAD endpoint (38 x 32 ms).
                pcm = bytes(9600) + _resample(samples, rate) + bytes(38 * 1024)
                start = time.perf_counter()
                previous = buffered._recognize_vosk(pcm, 16000)
                elapsed = (time.perf_counter() - start) * 1000
                # Accumulated prefix, then native volume ticks every four VAD windows.
                streaming.reset()
                start = time.perf_counter()
                offset = 0
                for end in range(10240, len(pcm), 4096):
                    time.sleep(max(0., start + (end - 9600)/32000 - time.perf_counter()))
                    streaming.feed(offset, pcm[offset:end])
                    offset = end
                time.sleep(max(0., start + (len(pcm) - 9600)/32000 - time.perf_counter()))
                end_speech = time.perf_counter()
                current = streaming.finish(pcm).result(timeout=10)
                residual = (time.perf_counter() - end_speech) * 1000
                results.append(dict(voice=voice, phrase=phrase, buffered=previous, live=current,
                                    buffered_ms=round(elapsed, 2), live_ms=round(residual, 2)))
                print(voice, previous, "->", current, f"{elapsed:.2f} -> {residual:.2f} ms", flush=True)
    finally:
        streaming.close()
    return dict(results=results, equal=sum(s["buffered"] == s["live"] for s in results),
                buffered_p50_ms=median(s["buffered_ms"] for s in results),
                live_p50_ms=median(s["live_ms"] for s in results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--commands", action="store_true", help="Use the mouse, keyboard and message corpus")
    opts = parser.parse_args()
    result = run(commands=opts.commands)
    if opts.out:
        opts.out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print({name: value for name, value in result.items() if name != "results"})
