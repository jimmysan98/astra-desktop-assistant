"""Bounded signal conditioning for mono 16 kHz PCM, in fixed 32 ms frames."""
from functools import lru_cache

import numpy as np


@lru_cache(maxsize=1)
def _high_pass():
    # Suppress a persistent mains fundamental and its second harmonic. This
    # linear-phase filter has a 12 ms delay and is used only after detecting hum.
    low = np.sinc(np.arange(-192, 193) * (2 * 155 / 16000)) * np.hanning(385)
    high = -low / low.sum()
    high[192] += 1
    return high.astype(np.float32)


class SpeechSignal:
    def __init__(self):
        self.tail = np.zeros(384, dtype=np.float32)
        self.hum = 0
        self.peak = 0.
        self.gain = 1.

    def block(self, data):
        x = np.frombuffer(data, dtype="<i2").astype(np.float32)
        if not x.size:
            return data
        # Detect sustained energy below 125 Hz. Exclude DC offsets and retain
        # the low end of a normal voice in the absence of a continuous hum.
        buf = np.concatenate((self.tail, x))
        self.tail = buf[-384:].copy()
        if len(x) == 512:
            power = np.dot(x, x)
            low = 0
            if power > 512 * 80**2:
                bins = np.fft.rfft(x)[1:5]
                low = 2 * np.vdot(bins, bins).real / 512
            if low > .90 * power:
                self.hum = min(3, self.hum + 1)
            elif self.hum < 3 or power < 512 * 20**2:
                self.hum = 0
        if self.hum == 3:
            x = np.convolve(buf, _high_pass(), mode="valid")
        peak = float(np.abs(x).max())
        # Recover after a loud playback transient without pumping between words.
        decay = .90 if self.peak > 1600. else .96
        self.peak = max(peak, self.peak * decay)
        # Only lift weak signals. Don't amplify silence or pump between words.
        gain = min(22., max(1., 1600. / self.peak)) if self.peak >= 8 else 1.
        if gain != self.gain:
            if gain < self.gain:
                # A quiet pre-roll can have 22x gain. Do not apply that gain
                # to the first consonant when the speaker starts talking.
                start = gain if gain == 1. else min(self.gain, 3200. / max(peak, 1.))
            else:
                start = min(self.gain, 32000. / max(peak, 1.))
            x *= np.linspace(start, gain, len(x), dtype=np.float32)
            self.gain = gain
        elif gain != 1.:
            x *= gain
        elif self.hum != 3:
            return data
        return x.clip(-32768, 32767).round().astype("<i2").tobytes()

    def process(self, pcm: bytes) -> bytes:
        return b"".join(self.block(pcm[i:i+1024]) for i in range(0, len(pcm), 1024))
