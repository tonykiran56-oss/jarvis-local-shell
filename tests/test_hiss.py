"""Проверка детектора шипения на синтетических сигналах (без микрофона)."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import hiss_detect as h  # noqa: E402

RATE, N = 48000, 8000
RNG = np.random.default_rng(1)
T = np.arange(N) / RATE


def pcm(x):
    return np.clip(x, -32768, 32767).astype(np.int16).tobytes()


def band_noise(lo, hi, amp):
    f = np.fft.rfftfreq(N, 1 / RATE)
    F = np.fft.rfft(RNG.standard_normal(N))
    F[(f < lo) | (f > hi)] = 0
    x = np.fft.irfft(F, N)
    return x / x.std() * amp


def vowel(f0=120, amp=2500):
    x = sum(np.sin(2 * np.pi * f0 * k * T) / k for k in range(1, 60))
    f = np.fft.rfftfreq(N, 1 / RATE)
    env = np.exp(-((f - 700) / 300) ** 2) + 0.6 * np.exp(-((f - 1200) / 300) ** 2)
    x = np.fft.irfft(np.fft.rfft(x) * env, N)
    return x / x.std() * amp


class T_(unittest.TestCase):
    def run_seq(self, seq):
        d = h.HissDetector(RATE, 0.7)
        return [d.feed(pcm(band_noise(3500, 9500, 1500) if s else vowel())) for s in seq]

    def test_continuous_hiss(self):
        self.assertTrue(any(self.run_seq([1] * 6)))

    def test_sh_sh_sh_with_gaps(self):
        self.assertTrue(any(self.run_seq([1, 1, 0, 1, 1, 0])))

    def test_voice_and_silence_do_not_trigger(self):
        self.assertFalse(any(self.run_seq([0] * 12)))
        d = h.HissDetector(RATE, 0.7)
        self.assertFalse(any(d.feed(pcm(np.zeros(N))) for _ in range(10)))

    def test_single_fricative_does_not_trigger(self):
        self.assertFalse(any(self.run_seq([0, 0, 1, 0, 0, 0])))

    def test_quiet_hiss_ignored(self):
        d = h.HissDetector(RATE, 0.7)
        self.assertFalse(any(d.feed(pcm(band_noise(3500, 9500, 100))) for _ in range(8)))


if __name__ == "__main__":
    unittest.main()
