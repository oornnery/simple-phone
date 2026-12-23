"""One call of an AsyncPhone: actions, typed waits and live streams."""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import replace
from functools import partial
from itertools import cycle
from typing import TypeVar

from .core.amd import by_words
from .core.call import Call as Native
from .core.rtp import RtpPacket
from .core.sip import SipMessage
from .events import CallEvents, Event
from .media import (
    AudioFrame,
    EchoFinder,
    Playback,
    Stream,
    playing,
    rms,
    silence,
    utterances,
)
from .models import (
    Amd,
    CallEnded,
    CallFailed,
    PhoneError,
    Report,
    Stats,
    WaitTimeout,
)
from .trace import Trace

PJ_EINVALIDOP = 70013  # pj/errno.h, not in the SWIG binding

E = TypeVar("E", bound=Event)  # wait_for(Call.Dtmf) returns a Call.Dtmf


class Call(CallEvents):
    """One call. Get it from phone.dial(), phone.call(), Phone.Incoming, or
    Phone.Transferred."""

    AUDIO_RATE = 8000  # call.audio(): 16-bit mono PCM, 20 ms frames

    def __init__(self, phone, ref, incoming=False):
        self.phone = phone
        self.ref = ref
        self.incoming = incoming
        self.destination = None  # the URI dialed, for outgoing calls
        self.call_id = self.remote_uri = self.state = None
        self.code, self.reason = None, ""  # last SIP status
        self.answered_at = None
        self.timeline = []  # every typed event of this call, in order
        self.transcript = []  # (speaker, text): "local" said, "remote" heard
        self.report: Report | None = None  # set when the call is over
        # wait_for(Call.Sip) twice finds two messages: each event type resumes
        # after its own previous match, without hiding other types.
        self._cursors = {}
        self._audio_queues = set()
        self._sounds = set()  # the Playbacks of playing(), told of a hold
        self._tones = cycle(EchoFinder.TONES)  # of round_trip()
        self._measuring = asyncio.Lock()
        self._streams = {}  # rate -> Stream used by say()
        self._changed = asyncio.Event()

    def __repr__(self):
        return f"<Call {self.ref} {self.state} {self.remote_uri or self.destination}>"

    # -- what happened --

    @property
    def trace(self) -> Trace:
        return Trace(e.message for e in self.timeline if isinstance(e, self.Sip))

    @property
    def rtp(self) -> list[RtpPacket]:
        """The RTP and RTCP packets so far, with Settings.capture_rtp."""
        return [p for e in self.timeline if isinstance(e, self.Rtp) for p in e.packets]

    @property
    def history(self) -> list[SipMessage]:
        """Responses received to our INVITE: provisional ones, then the final."""
        return [
            m
            for m in self.trace
            if m.direction == "RX" and not m.is_request and m.cseq_method == "INVITE"
        ]

    @property
    def response(self) -> SipMessage | None:
        """The final response to our INVITE (>= 200), once it arrived."""
        return next((m for m in reversed(self.history) if (m.code or 0) >= 200), None)

    @property
    def text_received(self) -> str:
        """RTT received so far (Call.Text), with backspaces applied."""
        received = "".join(e.text for e in self.timeline if isinstance(e, self.Text))
        chars = []
        for char in received:
            if char != "\b":
                chars.append(char)
            elif chars:
                chars.pop()
        return "".join(chars)

    @property
    def dtmf_sent(self) -> str:
        return "".join(e.digit for e in self.timeline if isinstance(e, self.DtmfSent))

    @property
    def dtmf_received(self) -> str:
        return "".join(e.digit for e in self.timeline if isinstance(e, self.Dtmf))

    def _push(self, event):
        self.timeline.append(event)
        self.call_id = event.call_id or self.call_id
        # StateChanged and Phone.Incoming carry it
        self.remote_uri = getattr(event, "remote_uri", None) or self.remote_uri
        if isinstance(event, self.StateChanged):
            self.state, self.code, self.reason = event.state, event.code, event.reason
            if self.state == "CONFIRMED" and self.answered_at is None:
                self.answered_at = event.at
            if self.state == "DISCONNECTED":
                for queue in self._audio_queues:
                    queue.put_nowait(None)  # ends every call.audio() stream
        elif isinstance(event, self.Ended):
            self.report = event.report
        elif isinstance(event, self.MediaChanged):
            for sound in self._sounds:  # no audio: they keep their place
                sound._hold(event.status != "ACTIVE")
        self._changed.set()

    def emit(self, event) -> None:
        """Add an event of your own (a CallEvent) to this call: it lands in
        the timeline, wait_for(), events() and the phone's handlers."""
        event = replace(event, phone=self.phone, call=self, ref=self.ref)
        self._push(event)
        self.phone._push(event)

    async def _do(self, action, *args, live=True, undo=None):
        """action(core call, *args) on the engine thread; Call arguments
        become their core calls. live=False: no error if the call is over.
        undo(core call, result) runs if the task is cancelled while waiting."""
        calls = self.phone._endpoint.calls

        def native(call):
            found = calls.get(call.ref)
            if found is None or found.ended_at:
                raise CallEnded("The call has ended")
            return found

        def run():
            if not live and self.ref not in calls:
                return None
            values = [native(a) if isinstance(a, Call) else a for a in args]
            return action(native(self) if live else calls[self.ref], *values)

        def revert(result):
            if undo is not None and self.ref in calls:
                undo(calls[self.ref], result)

        return await self.phone._run(run, undo=revert)

    @property
    def duration(self) -> float:
        """Seconds connected so far; final once the call is over."""
        if self.report is not None:
            return self.report.connected_seconds
        return time.time() - self.answered_at if self.answered_at else 0.0

    # -- actions --

    async def answer(self, code=200, **media) -> None:
        """Answer (1xx keeps it ringing, e.g. 183). `media`: media, wav,
        speaker, record for this call only, e.g. answer(media="echo")."""
        if media:
            await self._do(Native.configure, media)
        await self._do(Native.accept, code)

    async def reject(self, code=486) -> None:
        await self._do(Native.reject, code)

    async def hangup(self, timeout=10) -> Report:
        """Hang up (or decline) and wait for the final report."""
        if self.report is None:
            try:
                await self._do(Native.end)
            except PhoneError:
                if self.report is None and self.state != "DISCONNECTED":
                    raise  # not just a race with the far end hanging up
        return await self.ended(timeout)

    async def dtmf(self, digits, method="rfc4733") -> None:
        """Send DTMF: rfc4733 (RTP events), info (SIP INFO) or inband (tones
        in the audio itself). Returns at once: the digits go out one after the
        other, each with its Call.DtmfSent."""
        await self._do(Native.send_dtmf, digits, method)

    async def hold(self, timeout=None) -> CallEvents.MediaChanged:
        """Put the far end on hold. Returns the Call.MediaChanged that
        confirms it, once the re-INVITE is answered."""
        return await self._then(
            Native.hold, (), self.MediaChanged, lambda e: e.held, timeout
        )

    async def unhold(self, timeout=None) -> CallEvents.MediaChanged:
        return await self._then(
            Native.unhold, (), self.MediaChanged, lambda e: not e.held, timeout
        )

    async def transfer(self, target) -> None:
        """Blind transfer (REFER); progress arrives as Call.TransferStatus."""
        await self._do(Native.transfer, target)

    async def attended_transfer(self, other) -> None:
        """Transfer the far end of this call to the far end of `other`
        (REFER with Replaces); progress arrives as Call.TransferStatus.
        `other` ends when replaced; hang this call up after success."""
        await self._do(Native.transfer_to, other)

    async def conference(self, other, enabled=True) -> None:
        """Mix this call's audio with `other` (both far ends hear each other)."""
        await self._do(Native.conference, other, enabled)

    async def send_text(self, text) -> None:
        """RTT (RFC 4103): send `text` as typed ("\b" erases). Needs
        Settings(text=True) on both sides; arrives there as Call.Text."""
        await self._do(Native.send_text, text)

    async def dump(self, media=True) -> str:
        """PJSUA's text dump of the call: dialog, SDP and per-stream media."""
        return await self._do(Native.describe, media)

    async def mute(self, enabled=True) -> None:
        await self._do(Native.mute, enabled)

    async def gain(self, microphone=1.0, speaker=1.0) -> None:
        await self._do(Native.gain, microphone, speaker)

    async def record(self, path=None, mix="received") -> None:
        """Record the call to a WAV at `path`; None stops. `mix`: "received"
        (what the far end says), "both" (the two sides mixed) or "stereo"
        (received on the left channel, sent on the right)."""
        await self._do(Native.set_recording, str(path) if path else None, mix)

    @contextlib.asynccontextmanager
    async def recording(self, path, mix="received") -> AsyncGenerator[None]:
        """record() for the `async with` block: the file is complete after it."""
        await self._do(
            Native.set_recording,
            str(path),
            mix,
            undo=lambda call, _: call.set_recording(None),
        )
        try:
            yield
        finally:
            with contextlib.suppress(CallEnded):  # the hangup closed the file
                if self.report is None:
                    await self.record(None)

    async def play(self, path) -> None:
        """Send a WAV to the other side (mixed with the call's media) and
        return when it has played, or when the call ends."""
        async with self.playing(path) as sound:
            await sound.wait()

    @contextlib.asynccontextmanager
    async def playing(self, path, loop=False, start=0.0) -> AsyncGenerator[Playback]:
        """play() during the `async with` block, which goes on meanwhile, from
        `start` seconds into the file. The sound stops with the block or the
        call; pause() and resume() it, and ask its position()."""

        async def set_paused(token, paused):
            await self._do(Native.pause_play, token, paused, live=False)

        async def stop(token):
            if self.report is None:
                await self._do(Native.stop_play, token, live=False)

        open_ = partial(self._do, Native.play, str(path), loop, undo=Native.stop_play)
        async with playing(path, loop, start, open_, set_paused, stop) as sound:
            over = asyncio.ensure_future(self.ended())
            over.add_done_callback(lambda _: sound._end())
            self._sounds.add(sound)
            try:
                yield sound
            finally:
                self._sounds.discard(sound)
                over.cancel()

    # -- media --

    async def send(self, media, wav=None, *, loop=False) -> None:
        """Change what the call transmits: "silent", "echo", "mic", or
        "wav" with a file, e.g. send("wav", "notice.wav", loop=True).
        Streams, play() and say() mix on top of it."""
        await self._do(Native.set_source, media, str(wav) if wav else None, loop)

    async def speaker(self, enabled=True) -> None:
        """Play received audio on the sound card (or stop)."""
        await self._do(Native.set_speaker, enabled)

    async def stream(self, rate=8000) -> Stream:
        """A source fed from Python (16-bit mono PCM at `rate`), mixed into
        what the call transmits."""
        if rate not in self._streams:
            port = await self._do(Native.open_stream, rate)
            self._streams[rate] = Stream(port)
        return self._streams[rate]

    async def say(self, text, *, tts=None, interrupt=False) -> bool:
        """Speak `text` (TTS, sentence by sentence as it is synthesized).
        With interrupt=True, stop as soon as the other side starts talking.
        Returns True if everything was said."""
        tts = tts or self.phone.tts
        if tts is None:
            raise PhoneError("say() needs a TTS: AsyncPhone(..., tts=PiperTTS())")
        talking = asyncio.ensure_future(self._speech_started()) if interrupt else None
        self.transcript.append(("local", text))
        try:
            return await self._speak(tts, text, talking)
        finally:
            if talking is not None:
                talking.cancel()

    async def _speak(self, tts, text, talking):
        """Stream the TTS into the call; False if `talking` or the end cut it."""
        stream = None
        async for frame in tts.synthesize(text):
            stream = await self.stream(frame.rate)
            stream.write(frame)
            if barged_in(talking, stream):
                return False
        while stream is not None and stream.pending > 0:
            if self.report is not None or barged_in(talking, stream):
                return False
            await asyncio.sleep(0.02)
        return True

    async def _speech_started(self, min_ms=300, voice_rms=400):
        voiced = 0.0
        async for frame in self.audio():
            loud = rms(frame.pcm) >= voice_rms
            voiced = voiced + frame.seconds * 1000 if loud else 0.0
            if voiced >= min_ms:
                return

    async def listen(self, timeout=10, *, stt=None, **segmenter_options) -> str:
        """The next thing the other side says, transcribed ("" if nothing
        within `timeout`)."""
        stt = stt or self.phone.stt
        if stt is None:
            raise PhoneError("listen() needs an STT: AsyncPhone(..., stt=WhisperSTT())")
        try:
            async with asyncio.timeout(timeout):
                async for utterance in utterances(self, stt, **segmenter_options):
                    self.transcript.append(("remote", utterance.text))
                    return utterance.text
        except TimeoutError:
            pass
        return ""

    async def gather(self, length=None, *, timeout=5, finish_on="#") -> str:
        """DTMF digits received from now on: until `length` digits, the
        `finish_on` key (not included) or `timeout` seconds in total."""
        digits = ""
        try:
            async with asyncio.timeout(timeout):
                async for event in self.events(self.Dtmf):
                    if finish_on and event.digit == finish_on:
                        break
                    digits += event.digit
                    if length and len(digits) >= length:
                        break
        except TimeoutError:
            pass
        return digits

    async def request(
        self, method, body="", *, headers=None, content_type="", timeout=None
    ) -> CallEvents.Transaction:
        """In-dialog request (INFO, MESSAGE...). Returns its final
        Call.Transaction (method, code, reason)."""
        lines = tuple(f"{k}: {v}" for k, v in (headers or {}).items())
        index = len(self.timeline)
        request_id = await self._do(
            Native.send_request, method.upper(), lines, body, content_type
        )
        # Its own transaction: not a late answer to an earlier request, nor
        # one to a request sent at the same time.
        return await self._wait(
            self.Transaction,
            lambda e: e.request_id == request_id and e.code >= 200,
            timeout or self.phone.timeouts.request,
            True,
            index,
        )

    async def message(self, text, content_type="text/plain") -> CallEvents.Transaction:
        """MESSAGE inside the call."""
        return await self.request("MESSAGE", text, content_type=content_type)

    async def update(self) -> None:
        """UPDATE: refresh the session without a re-INVITE."""
        await self._do(Native.refresh)

    # -- waiting --

    async def _then(self, action, args, event_type, predicate, timeout):
        """Run `action`, a re-INVITE, then wait for the first matching event
        after it. It waits its turn behind a re-INVITE already under way (ours,
        or the one ICE sends after the answer), and sends it again when it
        crossed with one of the far end and both were refused (491)."""
        name = event_type.__name__
        timeout = timeout or self.phone.timeouts.request
        deadline = time.monotonic() + timeout

        def crossed(event):
            return (
                isinstance(event, self.Sip)
                and (event.message.code, event.message.cseq_method) == (491, "INVITE")
                and event.message.direction == "RX"
            )

        def settled(event):
            done = isinstance(event, event_type) and predicate(event)
            return done or crossed(event)

        try:
            while (left := deadline - time.monotonic()) > 0:
                index = len(self.timeline)
                pause = 0.02
                try:
                    await self._do(action, *args)
                except PhoneError as error:
                    busy = error.native and error.native.status == PJ_EINVALIDOP
                    if not busy or self.state != "CONFIRMED":
                        raise
                else:
                    event = await self._wait(Event, settled, left, True, index)
                    if not crossed(event):
                        self._cursors[event_type] = self._cursors[Event]
                        return event
                    # RFC 3261, 14.1: the end that made the call waits longer
                    pause = random.uniform(*((0, 2) if self.incoming else (2.1, 4)))
                pause = min(pause, max(0, deadline - time.monotonic()))
                with contextlib.suppress(WaitTimeout):  # a pause the end cuts short
                    await self._wait(Event, lambda e: False, pause, True, index)
        except CallFailed as error:
            raise CallFailed(error.code, error.reason, name) from None
        except WaitTimeout:
            pass
        raise WaitTimeout(name, timeout, self.state)

    async def wait_for(
        self, event_type: type[E], predicate=None, *, timeout=10, fail_on_end=True
    ) -> E:
        """The next `event_type` event (after the previous match of that type)
        for which predicate(event) is true. Raises CallFailed if the call
        ends first, WaitTimeout on timeout.

            await call.wait_for(Call.Sip, lambda e: e.message.code == 183)
        """

        start = self._cursors.get(event_type, 0)
        return await self._wait(event_type, predicate, timeout, fail_on_end, start)

    async def _wait(self, event_type, predicate, timeout, fail_on_end, index):
        """wait_for() from timeline[index]."""

        async def scan():
            nonlocal index
            while True:
                for event in self.timeline[index:]:
                    index += 1
                    if self._is_wanted(event, event_type, predicate, fail_on_end):
                        cursor = self._cursors.get(event_type, 0)
                        self._cursors[event_type] = max(cursor, index)
                        return event
                self._changed.clear()
                await self._changed.wait()

        try:
            return await asyncio.wait_for(scan(), timeout)
        except TimeoutError:
            raise WaitTimeout(event_type.__name__, timeout, self.state) from None

    def _is_wanted(self, event, event_type, predicate, fail_on_end):
        """True for the event wait_for() wants; CallFailed if the call ended first."""
        if isinstance(event, event_type) and (predicate is None or predicate(event)):
            return True
        if (
            fail_on_end
            and isinstance(event, self.StateChanged)
            and event.state == "DISCONNECTED"
        ):
            raise CallFailed(event.code, event.reason, event_type.__name__)
        return False

    async def answered(self, timeout=None) -> None:
        """Wait for 200 OK + ACK. Raises CallFailed with the SIP code."""
        await self.wait_for(self.Answered, timeout=timeout or self.phone.timeouts.setup)

    async def ended(self, timeout=None) -> Report:
        """Wait until the call is over, however it ends."""
        if self.report is None:
            await self.wait_for(self.Ended, timeout=timeout, fail_on_end=False)
        assert self.report is not None
        return self.report

    async def amd(self, timeout=10, settle=0.0, *, transcribe=0.0, **limits) -> Amd:
        """Who answered (Amd: human, machine, voicemail, sit, ivr...). With
        `settle`, keep listening that long for a beep, a SIT or a voice
        after "silence" that would change the result. `limits` are Settings'
        amd_* fields, for this call only: call.amd(amd_initial_silence_ms=5000).
        They apply to the decisions still to come.

        `transcribe`: also transcribe this many seconds of the far end with
        the phone's STT and judge the words: "leave a message" is voicemail,
        "not in service" sit, "press 1" ivr. Off by default: STT is costly."""
        if limits:
            await self._do(Native.set_amd_limits, limits)
        if transcribe and self.phone.stt is None:
            raise PhoneError(
                "amd(transcribe=...) needs an STT: AsyncPhone(..., stt=...)"
            )
        heard = (
            asyncio.ensure_future(self._transcript(transcribe)) if transcribe else None
        )
        try:
            amd = await self._amd_by_sound(timeout, settle)
            return amd if heard is None else self._amd_by_words(amd, await heard)
        finally:
            if heard is not None:
                heard.cancel()

    async def _amd_by_sound(self, timeout, settle):
        event = await self.wait_for(self.Amd, timeout=timeout)
        deadline = asyncio.get_running_loop().time() + settle
        while (left := deadline - asyncio.get_running_loop().time()) > 0:
            try:
                event = await self.wait_for(self.Amd, timeout=left)
            except PhoneError:
                break
        return event.amd

    async def _transcript(self, seconds):
        """What the far end says in the next `seconds`, in one STT pass."""
        pcm = bytearray()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                async for frame in self.audio():
                    pcm += frame.pcm
        if not pcm:
            return ""
        return (await self.phone.stt.transcribe(bytes(pcm), self.AUDIO_RATE)).strip()

    def _amd_by_words(self, amd, text):
        """The sound verdict, corrected by the transcript's words. A beep, a
        SIT or an early-media announcement says more than words do."""
        corrected = by_words(amd.raw, text)
        if corrected is None:
            return replace(amd, raw={**amd.raw, "transcript": text})
        better = Amd.parse(corrected)
        self.emit(self.Amd(amd=better))
        return better

    # -- live streams --

    async def events(self, *types: type[E]) -> AsyncIterator[E]:
        """New events of this call (of `types`, or all) until it ends."""
        index = len(self.timeline)
        while True:
            while index < len(self.timeline):
                event = self.timeline[index]
                index += 1
                if not types or isinstance(event, types):
                    yield event
                if isinstance(event, self.Ended):
                    return
            self._changed.clear()
            await self._changed.wait()

    async def levels(self) -> dict[str, int]:
        """Audio level now, 0 to 100: {"rx": from the far end, "tx": sent to it}.
        Poll it for a VU meter."""
        return await self._do(Native.levels)

    async def stats(self) -> AsyncIterator[Stats]:
        """Live RTP statistics, every stats_interval, until the call ends."""
        async for event in self.events(self.Stats):
            yield event.stats

    async def audio(self) -> AsyncIterator[AudioFrame]:
        """Received audio while the call lasts: 20 ms AudioFrames (16-bit
        little-endian mono PCM at AUDIO_RATE). Ends when the call ends."""
        async with contextlib.aclosing(self._received()) as frames:
            async for pcm, _ in frames:
                yield AudioFrame(pcm, self.AUDIO_RATE)

    async def round_trip(self, timeout=3.0) -> float:
        """Milliseconds the audio takes to come back from a far end that
        echoes it (an echo extension, media="echo"): network, jitter buffers
        and whatever is in the way. Sends a tone of 0.2 s and looks for it in
        what is received; WaitTimeout if it does not come back in time."""
        async with self._measuring:  # two tones at once would hide each other
            return await self._round_trip(EchoFinder(next(self._tones)), timeout)

    async def _round_trip(self, finder, timeout):
        # a stream of its own: what else the call sends does not delay the tone
        stream = await self._do(
            Native.open_stream, self.AUDIO_RATE, undo=Native.close_stream
        )

        def left():  # samples to send, read in the tick that took them
            return round(stream.pending() * stream.rate)

        async def find():
            async with contextlib.aclosing(self._received(left)) as frames:
                # a gap, or its start could be lost in the sound before it
                stream.write(silence(0.1, rate=stream.rate) + finder.marker)
                async for frame in frames:
                    if (delay := finder.feed(*frame)) is not None:
                        return delay
            raise CallEnded("The call ended before the tone came back")

        try:
            return await asyncio.wait_for(find(), timeout)
        except TimeoutError:
            raise WaitTimeout("echo of the tone", timeout, self.state) from None
        finally:
            with contextlib.suppress(PhoneError):  # the call has ended
                await self._do(Native.close_stream, stream, live=False)

    async def _received(self, probe=lambda: None):
        """(pcm, probe()) for each received frame, the probe called on the
        media thread."""
        if self.state == "DISCONNECTED":
            return
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()

        def consumer(pcm):  # PJMEDIA thread
            try:
                loop.call_soon_threadsafe(queue.put_nowait, (pcm, probe()))
            except RuntimeError:
                pass  # the loop is closed

        self._audio_queues.add(queue)
        token = None
        try:
            token = await self._do(Native.add_tap, consumer, undo=Native.remove_tap)
            while (frame := await queue.get()) is not None:
                yield frame
        finally:
            self._audio_queues.discard(queue)
            if token is not None and self.state != "DISCONNECTED":
                try:
                    await self._do(Native.remove_tap, token, live=False)
                except PhoneError:
                    pass


def barged_in(talking, stream):
    """True once the far end started talking; drops what was not said yet."""
    if talking is None or not talking.done():
        return False
    stream.clear()
    return True
