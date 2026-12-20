"""Recording of both directions of a call: mixed, or one per channel."""

import array
import threading
import wave

from .._native import pjsua2 as pj

RATE = 16000
FRAME = RATE // 50  # samples in 20 ms


class SidePort(pj.AudioMediaPort):
    """Conference port that hands one direction of the call to a Recording."""

    def __init__(self, name, write):
        super().__init__()
        self.write = write
        fmt = pj.MediaFormatAudio()
        fmt.init(pj.PJMEDIA_FORMAT_PCM, RATE, 1, 20000, 16)
        self.createPort(name, fmt)

    def onFrameReceived(self, frame):
        # Runs on a PJMEDIA thread: no pjsua2 calls, and never raise into C++.
        # The bridge also ticks a port nobody talks to, with an empty frame:
        # it counts as silence, so the two sides stay in step.
        try:
            audio = frame.type == pj.PJMEDIA_FRAME_TYPE_AUDIO
            self.write(bytes(frame.buf) if audio else bytes(FRAME * 2))
        except Exception:  # noqa: BLE001, S110 - must not raise into C++
            pass


def join(received, sent, stereo):
    """Two blocks of 16-bit mono PCM, as long as each other, in one: stereo
    (left received, right sent), or mixed."""
    a, b = array.array("h", received), array.array("h", sent)
    if stereo:
        out = array.array("h", bytes(len(received) * 2))
        out[::2], out[1::2] = a, b
        return out.tobytes()
    mixed = (max(-32768, min(32767, x + y)) for x, y in zip(a, b, strict=True))
    return array.array("h", mixed).tobytes()


class Recording:
    """A WAV at 16 kHz with what the call receives and what it sends."""

    def __init__(self, path, mix):
        self.stereo = mix == "stereo"
        self.lock = threading.Lock()
        self.pending = bytearray(), bytearray()  # received, sent
        self.file = wave.open(str(path), "wb")
        self.file.setnchannels(2 if self.stereo else 1)
        self.file.setsampwidth(2)
        self.file.setframerate(RATE)
        self.received = SidePort("rec-rx", lambda pcm: self.add(0, pcm))
        self.sent = SidePort("rec-tx", lambda pcm: self.add(1, pcm))

    def add(self, side, pcm):
        with self.lock:
            self.pending[side].extend(pcm)
            size = min(len(block) for block in self.pending)
            if size and self.file is not None:
                blocks = [bytes(block[:size]) for block in self.pending]
                for block in self.pending:
                    del block[:size]
                self.file.writeframesraw(join(*blocks, self.stereo))

    def close(self):
        """Finish the file. Destroy the two ports first."""
        with self.lock:
            file, self.file = self.file, None
        if file is not None:
            file.close()
