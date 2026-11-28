import math
import random
import struct
import unittest

from inband_dtmf import InbandDtmfDetector, LOW_FREQUENCIES, HIGH_FREQUENCIES, KEYS

SAMPLE_RATE = 16000
FRAME_BYTES = 640  # 20 ms, 16 bit mono


def tone(digit: str, ms: int, amplitude: int = 3000, noise: int = 200) -> list[int]:
    row = next(i for i, r in enumerate(KEYS) if digit in r)
    col = KEYS[row].index(digit)
    low, high = LOW_FREQUENCIES[row], HIGH_FREQUENCIES[col]
    return [
        int(amplitude * math.sin(2 * math.pi * low * i / SAMPLE_RATE)
            + amplitude * math.sin(2 * math.pi * high * i / SAMPLE_RATE)
            + random.gauss(0, noise))
        for i in range(SAMPLE_RATE * ms // 1000)
    ]


def silence(ms: int, noise: int = 200) -> list[int]:
    return [int(random.gauss(0, noise)) for _ in range(SAMPLE_RATE * ms // 1000)]


def detect(samples: list[int]) -> list[str]:
    data = struct.pack('<%dh' % len(samples), *samples)
    detector = InbandDtmfDetector(SAMPLE_RATE)
    result = []
    for i in range(0, len(data) - FRAME_BYTES + 1, FRAME_BYTES):
        digit = detector.process(data[i:i + FRAME_BYTES])
        if digit:
            result.append(digit)
    return result


class InbandDtmfTest(unittest.TestCase):
    def setUp(self):
        random.seed(42)

    def test_detects_all_digits(self):
        samples: list[int] = []
        for d in '1234567890*#ABCD':
            samples += tone(d, 70) + silence(70)
        self.assertEqual(detect(samples), list('1234567890*#ABCD'))

    def test_repeated_digit_is_reported_twice(self):
        self.assertEqual(detect(tone('3', 70) + silence(80) + tone('3', 70) + silence(80)), ['3', '3'])

    def test_long_tone_is_reported_once(self):
        self.assertEqual(detect(tone('5', 600) + silence(100)), ['5'])

    def test_noise_and_single_frequency_are_ignored(self):
        single = [int(3000 * math.sin(2 * math.pi * 1000 * i / SAMPLE_RATE)) for i in range(SAMPLE_RATE)]
        self.assertEqual(detect(silence(1000, noise=3000) + single), [])

    def test_too_short_tone_is_ignored(self):
        self.assertEqual(detect(silence(30) + tone('7', 20) + silence(100)), [])


if __name__ == '__main__':
    unittest.main()
