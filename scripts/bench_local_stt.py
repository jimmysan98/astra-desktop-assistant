"""Offline Silero/Vosk comparison. No microphone, output device, cloud, or command execution."""
from collections import Counter
import os
from pathlib import Path
import re
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0", ASTRA_TTS="silero", ASTRA_STT="vosk",
                  ASTRA_DEVICE="cpu", ASTRA_TORCH_THREADS="2")

from app.providers.stt import SpeechRecognizer, _resample
from app.providers.tts import SpeechSynthesizer


PHRASES = (
    "Астра, хочу играть!", "Хочу играть, Астра.", "Астра, открой почту.", "Астра, рабочий режим.",
    "Астра, громкость пятьдесят процентов.", "Луна, включи музыку.", "Привет, как дела?",
    "Скажи, который сейчас час?", "Хочу играть.", "Завтра хочу играть.", "Сестра, хочу играть.",
    "Астрахань сегодня солнечная.",
)


def normalize(text):
    return " ".join(re.findall("[а-я]+", text.lower().replace("ё", "е")))


def clips(voices):
    import torch
    torch.manual_seed(271)
    tts = SpeechSynthesizer()
    for vi, voice in enumerate(voices):
        for i, phrase in enumerate(PHRASES):
            pcm, sr = tts._synthesize("silero", phrase, "neutral", voice)
            audio = np.frombuffer(_resample(pcm, sr), "<i2").astype(float)
            rms = np.sqrt(np.mean(audio*audio))
            padded = np.pad(audio, (2880, 6080))
            t = np.arange(padded.size)/16000
            noise = np.random.default_rng(vi*128+i).standard_normal(len(t))
            hum = 1600*np.sin(2*np.pi*53*t) + 500*np.sin(2*np.pi*106*t)
            for condition, signal in (("plain", padded), ("quiet", padded*(24/rms)+noise*1.2),
                                      ("hum", padded*(780/rms)+hum+noise*75)):
                data = np.clip(signal, -32768, 32767).round().astype("<i2").tobytes()
                yield voice, condition, normalize(phrase), data


def main():
    import argparse
    from unittest.mock import patch
    from contextlib import nullcontext
    from app.providers.speech_signal import SpeechSignal
    import vosk
    vosk.SetLogLevel(-1)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", action="store_true", help="Decode without the new signal processor")
    parser.add_argument("--voices", type=int, choices=range(1,6), default=5)
    args = parser.parse_args()
    voices = ("aidar", "baya", "xenia", "eugene", "kseniya")[:args.voices]
    rec = SpeechRecognizer()
    score = Counter()
    with patch.object(SpeechSignal, "process", lambda self, data: data) if args.baseline else nullcontext():
        for voice, condition, expected, data in clips(voices):
            actual = normalize(rec._recognize_vosk(data, 16000))
            score[condition] += int(actual == expected)
            if actual != expected:
                print(voice, condition, expected, "->", actual, flush=True)
    for name, total in score.items():
        print(f"{name} {total}/{len(voices)*len(PHRASES)}")


if __name__ == "__main__":
    main()
