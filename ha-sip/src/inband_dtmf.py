"""
In-band DTMF detection.

Some PBXs (e.g. AVM FRITZ!Box towards registered IP phones) send key presses only as audio tones inside
the RTP stream instead of RFC 2833 events or SIP INFO. pjsip does not detect those, so ha-sip never sees
the digits. This module adds a small Goertzel based detector that is fed with the received call audio.
"""
from __future__ import annotations

import math
import time
from array import array
from collections import deque
from typing import Deque, List, Optional, Tuple

import pjsua2 as pj

SAMPLE_RATE = 16000
FRAME_TIME_USEC = 20000

LOW_FREQUENCIES = (697, 770, 852, 941)
HIGH_FREQUENCIES = (1209, 1336, 1477, 1633)
KEYS = (
    ('1', '2', '3', 'A'),
    ('4', '5', '6', 'B'),
    ('7', '8', '9', 'C'),
    ('*', '0', '#', 'D'),
)

# minimum mean square amplitude of a frame (16 bit samples) to be considered at all (~ -45 dBFS)
MIN_MEAN_SQUARE = 4000.0
# share of the frame energy that must be contained in the two detected tones
MIN_TONE_RATIO = 0.5
# strongest tone of a group must be this much stronger than the second strongest of the same group
MIN_GROUP_DOMINANCE = 4.0
# allowed level difference between low and high tone (power ratio, ~13 dB; short 20 ms frames are imprecise)
MAX_TWIST = 20.0
# frames (20 ms each) a digit must be present before it is reported
MIN_ON_FRAMES = 2
# frames without (or with a different) digit needed before the same digit can be reported again
MIN_OFF_FRAMES = 2


class InbandDtmfDetector:
    """Pure python Goertzel DTMF detector for 16 bit mono little endian PCM frames."""

    def __init__(self, sample_rate: int = SAMPLE_RATE):
        self.sample_rate = sample_rate
        self.frequencies = LOW_FREQUENCIES + HIGH_FREQUENCIES
        self.coefficients = [2.0 * math.cos(2.0 * math.pi * f / sample_rate) for f in self.frequencies]
        self.candidate: Optional[str] = None
        self.candidate_frames = 0
        self.off_frames = MIN_OFF_FRAMES
        self.reported: Optional[str] = None

    def detect_frame(self, pcm: bytes) -> Optional[str]:
        """Return the digit that is dominant in this frame or None."""
        samples = array('h')
        samples.frombytes(pcm[:len(pcm) - (len(pcm) % 2)])
        n = len(samples)
        if n == 0:
            return None
        energy = 0.0
        for v in samples:
            energy += v * v
        if energy / n < MIN_MEAN_SQUARE:
            return None
        powers = []
        for k in self.coefficients:
            s1 = 0.0
            s2 = 0.0
            for v in samples:
                s0 = v + k * s1 - s2
                s2 = s1
                s1 = s0
            powers.append(s1 * s1 + s2 * s2 - k * s1 * s2)
        low = powers[:4]
        high = powers[4:]
        low_index = max(range(4), key=lambda i: low[i])
        high_index = max(range(4), key=lambda i: high[i])
        low_power = low[low_index]
        high_power = high[high_index]
        if low_power <= 0 or high_power <= 0:
            return None
        second_low = max(p for i, p in enumerate(low) if i != low_index)
        second_high = max(p for i, p in enumerate(high) if i != high_index)
        if low_power < MIN_GROUP_DOMINANCE * second_low or high_power < MIN_GROUP_DOMINANCE * second_high:
            return None
        twist = high_power / low_power
        if twist > MAX_TWIST or twist < 1.0 / MAX_TWIST:
            return None
        # a pure sine of amplitude A gives a Goertzel power of (A * n / 2) ** 2 and an energy of A ** 2 * n / 2
        tone_ratio = (low_power + high_power) / (energy * n / 2.0)
        if tone_ratio < MIN_TONE_RATIO:
            return None
        return KEYS[low_index][high_index]

    def process(self, pcm: bytes) -> Optional[str]:
        """Feed one frame, return a digit once when it has been stable for MIN_ON_FRAMES frames."""
        digit = self.detect_frame(pcm)
        if digit is None or digit != self.candidate:
            if digit is None:
                self.off_frames += 1
                if self.off_frames >= MIN_OFF_FRAMES:
                    self.reported = None
            else:
                self.off_frames = 0
            self.candidate = digit
            self.candidate_frames = 1 if digit else 0
            if digit is None or digit == self.reported:
                return None
        else:
            self.candidate_frames += 1
            self.off_frames = 0
        if self.candidate and self.candidate_frames >= MIN_ON_FRAMES and self.candidate != self.reported:
            self.reported = self.candidate
            return self.candidate
        return None


class InbandDtmfPort(pj.AudioMediaPort):
    """
    Conference bridge port that receives the remote audio of a call.

    onFrameReceived runs in the pjmedia clock thread, so it only queues the raw frame. The frames are
    analysed in the main thread by calling poll().
    """

    def __init__(self):
        super().__init__()
        self.frames: Deque[bytes] = deque(maxlen=250)
        self.detector = InbandDtmfDetector(SAMPLE_RATE)

    def create(self, name: str) -> None:
        fmt = pj.MediaFormatAudio()
        fmt.type = pj.PJMEDIA_TYPE_AUDIO
        fmt.clockRate = SAMPLE_RATE
        fmt.channelCount = 1
        fmt.bitsPerSample = 16
        fmt.frameTimeUsec = FRAME_TIME_USEC
        self.createPort(name, fmt)

    def onFrameReceived(self, frame: pj.MediaFrame) -> None:
        if frame.type != pj.PJMEDIA_FRAME_TYPE_AUDIO or frame.size == 0:
            self.frames.append(b'')
            return
        buffer = bytearray(frame.buf.size())
        frame.buf.copy_to_bytearray(buffer)
        self.frames.append(bytes(buffer))

    def poll(self) -> List[str]:
        digits = []
        while self.frames:
            pcm = self.frames.popleft()
            digit = self.detector.process(pcm) if pcm else self.detector.process(b'')
            if digit:
                digits.append(digit)
        return digits


# Ports are kept alive for a moment after the call ended, so the clock thread never calls into a
# destroyed python object.
_retired_ports: List[Tuple[float, InbandDtmfPort]] = []
RETIRE_SECONDS = 5.0


def retire_port(port: Optional[InbandDtmfPort]) -> None:
    now = time.time()
    _retired_ports[:] = [(t, p) for (t, p) in _retired_ports if now - t < RETIRE_SECONDS]
    if port is not None:
        _retired_ports.append((now, port))
