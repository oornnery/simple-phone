"""Audio of a call: frames, sources and sinks, and speech engines.

    await call.send("echo")                  # what the call transmits
    await call.record("in.wav")              # what it receives, to a file
    async for frame in call.audio(): ...     # AudioFrame
    stream = await call.stream(rate=16000)   # Python-fed source
    await call.say("Hello")                  # TTS through a stream
    text = await call.listen()               # next utterance, via STT
    async with call.playing("in.wav") as sound: ...  # sound.pause(), .resume()
    save_wav("beep.wav", tone(880, 0.3))     # test audio: tone, noise, silence

Speech engines are protocols: anything with `async transcribe(pcm, rate)`
(STT) or `synthesize(text)` yielding AudioFrames (TTS). WhisperSTT
(faster-whisper) and PiperTTS (Piper voices) run locally.
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import math
import os
import random
import sys
import time
import wave
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Protocol

from .models import PhoneError


@dataclass(frozen=True)
class AudioFrame:
    """16-bit little-endian mono PCM."""

    pcm: bytes
    rate: int = 8000
    at: float = field(default_factory=time.time)

    @property
    def seconds(self):
        return len(self.pcm) / 2 / self.rate


class Stream:
    """A source fed from Python, from call.stream(rate). write() never
    blocks; clear() drops what has not played yet (barge-in)."""

    def __init__(self, buffer):
        self._port = buffer  # core StreamBuffer; the native port stays in core
        self.rate = buffer.rate

    def write(self, audio):
        if isinstance(audio, AudioFrame):
            if audio.rate != self.rate:
                raise ValueError(f"frame at {audio.rate} Hz, stream at {self.rate} Hz")
            audio = audio.pcm
        self._port.write(audio)

    def clear(self):
        self._port.clear()

    @property
    def pending(self):
        """Seconds of audio still to play."""
        return self._port.pending()

    async def drain(self):
        while self._port.pending() > 0:
            await asyncio.sleep(0.02)


class Microphone:
    """The microphone while phone.recording() records it."""

    def __init__(self, level):
        self._level = level

    async def level(self) -> int:
        """Audio level now, 0 to 100, as in call.levels()."""
        return await self._level()


class Playback:
    """A sound that is playing, from phone.playing() or call.playing()."""

    def __init__(self, seconds, set_paused, start=0.0, length=math.inf):
        self.paused = self._held = False
        self._seconds = seconds  # of sound still to play
        self._set_paused = set_paused
        # seconds into the file, and since when it has been playing from there
        self._at, self._since, self._length = start, None, length
        self._loop, self._changed = asyncio.get_running_loop(), asyncio.Event()
        self._over = False
        self._error: BaseException | None = None
        self._task = asyncio.ensure_future(self._play())

    def pause(self) -> None:
        """Stop the sound, keeping its place in the file. No await: like
        resume(), it works from any thread."""
        self._set(True)

    def resume(self) -> None:
        self._set(False)

    def position(self) -> float:
        """Where in the file the sound is, in seconds, by this object's clock:
        right to about a tenth of a second. After it stops, where it stopped."""
        at, since = self._at, self._since
        if since is not None:
            at += self._loop.time() - since
        return at % self._length if math.isinf(self._seconds) else min(at, self._length)

    async def wait(self) -> None:
        """Return when it has played to the end, pauses included, or when
        it is stopped. With loop=True that is the end of the call."""
        await asyncio.wait({self._task})
        self._check()

    def _set(self, paused):
        self.paused = paused
        with contextlib.suppress(RuntimeError):  # the loop has closed
            self._loop.call_soon_threadsafe(self._changed.set)

    def _hold(self, held):
        """The call's audio stopped or came back: the sound waits with it."""
        self._held = held
        self._changed.set()

    def _end(self):
        self._over = True
        self._changed.set()

    def _check(self):
        """Raise, once, what went wrong while it played."""
        error, self._error = self._error, None
        if error is not None:
            raise error

    async def _play(self):
        paused = False
        try:
            while self._seconds > 0 and not self._over:
                self._changed.clear()
                if (self.paused or self._held) != paused:
                    await self._set_paused(not paused)
                    paused = not paused
                started = self._loop.time()
                self._since = None if paused else started
                endless = paused or math.isinf(self._seconds)
                try:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(
                            self._changed.wait(), None if endless else self._seconds
                        )
                finally:  # also when the block ends and cancels this task
                    if not paused:
                        played = self._loop.time() - started
                        self._seconds -= played
                        self._at, self._since = self._at + played, None
        except PhoneError as error:
            self._error = error


@contextlib.asynccontextmanager
async def playing(
    path, loop, start, open_, set_paused, stop
) -> AsyncGenerator[Playback]:
    """What phone.playing() and call.playing() share. `open_(sample)` opens the
    WAV there, paused, and returns a token for `set_paused(token, paused)` and
    `stop(token)`."""
    with wave.open(str(path), "rb") as audio:
        rate, channels = audio.getframerate(), audio.getnchannels()
        seconds = audio.getnframes() / rate
    if not 0 <= start <= seconds:
        raise ValueError(f"start={start} is outside the {seconds:.3f} s of {path}")

    # PJSIP counts the samples of every channel: a frame is `channels` of them
    token = await open_(int(start * rate) * channels)
    sound = None
    try:
        await set_paused(token, False)
        left = math.inf if loop else seconds - start + 0.2
        sound = Playback(left, partial(set_paused, token), start, seconds)
        yield sound
        sound._check()
    finally:
        if sound is not None:
            sound._task.cancel()
        with contextlib.suppress(PhoneError):  # the call or the phone is over
            await stop(token)


# -- speech engines --


class STT(Protocol):
    async def transcribe(self, pcm: bytes, rate: int) -> str: ...


class TTS(Protocol):
    def synthesize(self, text: str) -> AsyncIterator[AudioFrame]: ...


def rms(pcm):
    samples = array.array("h", pcm)
    if sys.byteorder == "big":
        samples.byteswap()
    return (sum(x * x for x in samples) / len(samples)) ** 0.5 if samples else 0.0


# -- test audio: 16-bit mono PCM bytes, to send, stream or save as WAV --


def tone(hz, seconds, *, rate=8000, volume=8000) -> bytes:
    """A sine wave: a beep, a test tone, a SIT tone."""
    step = 2 * math.pi * hz / rate
    return _pcm(volume * math.sin(step * i) for i in range(round(rate * seconds)))


def noise(seconds, *, rate=8000, level=3000, seed=1) -> bytes:
    """Noise as loud as speech but with no pitch: the AMD and listen() take
    it for someone talking."""
    rng = random.Random(seed)
    return _pcm(rng.gauss(0, level) for _ in range(round(rate * seconds)))


def silence(seconds, *, rate=8000) -> bytes:
    return bytes(2 * round(rate * seconds))


def save_wav(path, pcm, rate=8000) -> Path:
    """Write PCM to a WAV file, e.g. for call.send("wav", path)."""
    path = Path(path)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm)
    return path


def _pcm(values):
    samples = array.array("h", (max(-32768, min(32767, int(v))) for v in values))
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


class EchoFinder:
    """Finds `marker` in the received audio and tells how long it took to come
    back. Both ends are counted in samples of the conference bridge, which
    takes a frame to send and hands over a received one at each tick."""

    # Not DTMF, SIT, fax or call-progress tones. Whole cycles in a WINDOW, so
    # that one is not heard as another: each measure takes the next, and the
    # late echo of a measure given up is not the one of the measure after it.
    TONES = (1600, 1700, 1900, 2000)
    RATE = 8000
    WINDOW = 80  # 10 ms, a whole number of cycles
    HOP = 10
    HELD = 64  # windows in a row (80 ms) that make it the marker, not a click
    MIN_LEVEL = 50  # amplitude, of 32767

    def __init__(self, hz=TONES[0]):
        self.hz = hz
        self.marker = tone(hz, 0.2, rate=self.RATE)
        self.samples = array.array("h")
        self.sent = None  # index of the sample where the marker went out
        self.at = 0  # start of the next window
        self.levels = []  # amplitudes of the windows in a row with the tone

    def feed(self, pcm, left):
        """A received frame, and the samples still to send after its tick.
        Returns the delay in ms when the marker has come back."""
        length = len(self.marker) // 2
        if self.sent is None and left < length:
            taken = length - left  # of the marker, in this tick
            self.sent = len(self.samples) + len(pcm) // 2 - taken
        self.samples.frombytes(pcm)
        while self.at + self.WINDOW <= len(self.samples):
            window = self.samples[self.at : self.at + self.WINDOW]
            level = self._tone(window)
            self.levels = [*self.levels, level] if level else []
            self.at += self.HOP
            if len(self.levels) == self.HELD:
                begin = self._begin()
                if self.sent is not None and begin >= self.sent:
                    return 1000 * (begin - self.sent) / self.RATE
        return None

    def _begin(self):
        # The window whose centre is on the first sample hears half of the tone.
        half = max(self.levels) / 2
        first = next(i for i, level in enumerate(self.levels) if level >= half)
        return self.at - (self.HELD - first) * self.HOP + self.WINDOW // 2

    def _tone(self, window):
        """Amplitude of the tone, or 0 if it is not most of what is heard."""
        turn = 2 * math.pi * self.hz / self.RATE
        real = sum(x * math.cos(turn * i) for i, x in enumerate(window))
        imag = sum(x * math.sin(turn * i) for i, x in enumerate(window))
        level = 2 * math.hypot(real, imag) / len(window)
        energy = sum(x * x for x in window) / len(window)
        return level if level > self.MIN_LEVEL and level**2 / 2 > energy / 2 else 0


class Segmenter:
    """Cuts a stream of PCM frames into utterances: speech that ends after
    `end_silence_ms` of quiet. Pure Python, so it can be tested offline."""

    def __init__(
        self,
        rate=8000,
        voice_rms=400,  # same threshold as the AMD detector
        end_silence_ms=700,  # IVR prompts pause ~300-500 ms between phrases
        min_voice_ms=250,  # shorter bursts are clicks, not speech
        max_ms=15000,
        preroll_ms=200,  # keep the start of the first word
    ):
        self.rate = rate
        self.voice_energy = voice_rms * voice_rms
        self.end_silence_ms = end_silence_ms
        self.min_voice_ms = min_voice_ms
        self.max_ms = max_ms
        self.preroll = deque(maxlen=max(1, preroll_ms // 20))
        self.frames = None  # list while collecting an utterance
        self.voice_ms = self.silence_ms = self.total_ms = 0.0

    def feed(self, pcm):
        """One frame in; the finished utterance's PCM out, or None."""
        if not pcm:
            return None
        ms = 1000 * len(pcm) / 2 / self.rate
        voiced = rms(pcm) ** 2 >= self.voice_energy
        if self.frames is None:
            if not voiced:
                self.preroll.append(pcm)
                return None
            self.frames = [*self.preroll, pcm]
            self.preroll.clear()
            self.voice_ms, self.silence_ms, self.total_ms = ms, 0.0, ms
            return None
        self.frames.append(pcm)
        self.total_ms += ms
        if voiced:
            self.voice_ms += ms
            self.silence_ms = 0.0
        else:
            self.silence_ms += ms
        if self.silence_ms >= self.end_silence_ms or self.total_ms >= self.max_ms:
            return self.flush()
        return None

    def flush(self):
        """The utterance in progress, if it is long enough (the audio ended)."""
        frames, self.frames = self.frames, None
        if frames is not None and self.voice_ms >= self.min_voice_ms:
            return b"".join(frames)
        return None


@dataclass
class Utterance:
    text: str
    pcm: bytes  # 16-bit mono at `rate`
    rate: int = 8000
    at: float = field(default_factory=time.time)

    @property
    def seconds(self):
        return len(self.pcm) / 2 / self.rate


async def utterances(call, stt, **segmenter_options):
    """What the other side says, one transcribed utterance at a time, until
    the call ends."""
    segmenter = Segmenter(call.AUDIO_RATE, **segmenter_options)
    async for pcm in _pieces(call, segmenter):
        text = (await stt.transcribe(pcm, call.AUDIO_RATE)).strip()
        if text:
            yield Utterance(text, pcm, call.AUDIO_RATE)


async def _pieces(call, segmenter):
    """Finished utterances, then whatever was being said when the audio
    ended (the other side often hangs up right after speaking)."""
    async for frame in call.audio():
        if (pcm := segmenter.feed(frame.pcm)) is not None:
            yield pcm
    if (pcm := segmenter.flush()) is not None:
        yield pcm


def missing_engine(name, extra):
    """The error for a speech engine that is not installed."""
    if sys.version_info >= (3, 15):  # the extras install nothing here
        return RuntimeError(
            f"{name} needs Python 3.14 or older: onnxruntime, which it depends"
            " on, has no wheel for 3.15 yet"
        )
    return RuntimeError(f"{name} is not installed: pip install 'simple-phone[{extra}]'")


class WhisperSTT:
    """Local speech-to-text, Whisper models via faster-whisper (pip install 'simple-phone[stt]').

    The model loads on first use (or `await stt.load()`). Runs in a worker
    thread, never on the loop. Measured on 8 kHz IVR prompts (4-core CPU,
    int8): "base" ~0.3-0.4 s per second of speech, "small" ~0.7-1.1 s with no
    better accuracy on telephone audio. Keywords still come out wrong now and
    then ("CPF" -> "CTF"): write rules that tolerate it, or use a model-based
    decider.
    """

    def __init__(self, model="base", language="en", device="cpu", **options):
        self.model_name = model
        self.language = language
        self.device = device
        self.options: dict = {"compute_type": "int8", **options}
        self.model = None

    async def load(self):
        await asyncio.to_thread(self._load)

    def _load(self):
        if self.model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise missing_engine("WhisperSTT", "stt") from exc
            self.model = WhisperModel(
                self.model_name, device=self.device, **self.options
            )
        return self.model

    async def transcribe(self, pcm, rate=8000):
        return await asyncio.to_thread(self._transcribe, pcm, rate)

    def _transcribe(self, pcm, rate):
        import numpy as np  # comes with faster-whisper

        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        if rate != 16000:  # Whisper wants 16 kHz
            positions = np.arange(int(len(audio) * 16000 / rate)) * rate / 16000
            audio = np.interp(positions, np.arange(len(audio)), audio).astype(
                np.float32
            )
        segments, _ = self._load().transcribe(
            audio,
            language=self.language,
            beam_size=1,
            condition_on_previous_text=False,
        )
        return " ".join(s.text.strip() for s in segments).strip()


class PiperTTS:
    """Local text-to-speech with Piper voices (pip install 'simple-phone[tts]').

    `voice` is a Piper voice name (downloaded once into `voices_dir`, default
    ~/.cache/simple-phone/voices or TTS_VOICES_DIR) or a path to an .onnx
    file. synthesize() yields one AudioFrame per sentence as soon as it is
    ready, so a call can start speaking before the whole text is done.
    """

    def __init__(self, voice="en_US-lessac-medium", voices_dir=None):
        self.voice_name = voice
        cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        self.voices_dir = Path(
            voices_dir
            or os.environ.get("TTS_VOICES_DIR")
            or cache / "simple-phone" / "voices"
        )
        self.voice = None

    async def load(self):
        await asyncio.to_thread(self._load)

    def _load(self):
        if self.voice is None:
            try:
                from piper import PiperVoice
                from piper.download_voices import download_voice
            except ImportError as exc:
                raise missing_engine("PiperTTS", "tts") from exc
            model = Path(self.voice_name)
            if model.suffix != ".onnx":
                model = self.voices_dir / f"{self.voice_name}.onnx"
                if not model.is_file():
                    self.voices_dir.mkdir(parents=True, exist_ok=True)
                    download_voice(self.voice_name, self.voices_dir)
            self.voice = PiperVoice.load(model)
        return self.voice

    async def synthesize(self, text):
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()

        def work():  # worker thread: Piper is synchronous
            try:
                for chunk in self._load().synthesize(text):
                    frame = AudioFrame(chunk.audio_int16_bytes, chunk.sample_rate)
                    loop.call_soon_threadsafe(queue.put_nowait, frame)
            except Exception as error:  # noqa: BLE001 - re-raised on the loop
                loop.call_soon_threadsafe(queue.put_nowait, error)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        worker = asyncio.ensure_future(asyncio.to_thread(work))
        try:
            while (item := await queue.get()) is not None:
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            await worker
