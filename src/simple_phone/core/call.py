"""One call: state timeline, audio wiring and RTP statistics."""

import gc
import threading
import time
from collections import deque
from dataclasses import replace
from itertools import count
from uuid import uuid4

from .._native import pjsua2 as pj
from ..events import CallEvents as C
from ..models import Amd
from .amd import LIMITS, Detector
from .config import DTMF_DIGITS, RECORD_MIXES
from .metrics import (
    DIRECTIONS,
    codec_setting,
    direction,
    estimate_mos,
    jitter_buffer,
    millis,
    ssrc,
    time_ms,
    utc_now,
    xr,
)
from .recording import Recording
from .rtp import read_packets
from .sdp import codec_names, keep_codecs
from .sip import SipMessage

TAP_RATE = 8000  # received audio handed to Python: 16-bit mono, 20 ms frames
_tokens = count(1)
# Not in the SWIG binding: pjmedia_stream_dtmf_event_flags, pjsua.h
DTMF_IS_UPDATE, DTMF_IS_END = 1 << 0, 1 << 1
UNKNOWN_DTMF_DURATION = 0xFFFFFFFF  # PJSUA_UNKNOWN_DTMF_DURATION
# How long a digit we send lasts, ms
RFC4733_MS = 200  # PJMEDIA_DTMF_DURATION_MSEC
INFO_MS = 160  # PJSUA_CALL_SEND_DTMF_DURATION_DEFAULT
INBAND_MS = INBAND_GAP_MS = 100
MEDIA_STATUS = {0: "NONE", 1: "ACTIVE", 2: "LOCAL_HOLD", 3: "REMOTE_HOLD", 4: "ERROR"}


class TapPort(pj.AudioMediaPort):
    """Conference port that hands received audio to Python consumers
    (the AMD detector, Call.add_tap callbacks)."""

    def __init__(self):
        super().__init__()
        self.consumers = []  # replaced as a whole, read on the media thread
        fmt = pj.MediaFormatAudio()
        fmt.init(pj.PJMEDIA_FORMAT_PCM, TAP_RATE, 1, 20000, 16)
        self.createPort("tap", fmt)

    def onFrameReceived(self, frame):
        # Runs on a PJMEDIA thread: no pjsua2 calls, and never raise into C++.
        try:
            if frame.type == pj.PJMEDIA_FRAME_TYPE_AUDIO:
                pcm = pj.frameBytes(frame)
                for consumer in self.consumers:
                    consumer(pcm)
        except Exception:  # noqa: BLE001, S110 - must not raise into C++
            pass


def destroy_native(port):
    """Delete a Python-backed native object (a conference port, a Buddy)
    while its Python object lives. A Buddy left to Account.shutdown() would
    be deleted twice: once there, once by the proxy.

    The bridge may still be inside put/get_frame (holding the port's grp_lock,
    waiting for the GIL) when the port goes away. If the native delete runs
    from the proxy's dealloc, that callback then lands on a dead Python object
    and segfaults. Deleting it explicitly first makes ~AudioMediaPort wait for
    the callback (GIL released) while self is still valid; disowned after.
    """
    if port is not None and port.thisown:
        port.__swig_destroy__(port)


class StreamBuffer:
    """Audio waiting to be sent: written by Python (any thread), read by the
    media thread. Handed to the API instead of the port itself, so the native
    port is never destroyed outside the engine thread."""

    def __init__(self, rate):
        self.rate = rate
        self.frame_bytes = rate // 50 * 2  # 20 ms of 16-bit mono
        self.data = bytearray()
        self.lock = threading.Lock()

    def write(self, pcm):
        with self.lock:
            self.data += pcm

    def clear(self):  # drop what was not played yet (barge-in)
        with self.lock:
            self.data.clear()

    def pending(self):
        """Seconds of audio still to play."""
        with self.lock:
            return len(self.data) / 2 / self.rate

    def take(self):
        with self.lock:
            chunk = bytes(self.data[: self.frame_bytes])
            del self.data[: self.frame_bytes]
        return chunk.ljust(self.frame_bytes, b"\0")


class StreamPort(pj.AudioMediaPort):
    """Conference port that sends what Python writes to its StreamBuffer;
    silence when the buffer is empty."""

    def __init__(self, rate=8000):
        super().__init__()
        self.buffer = StreamBuffer(rate)
        fmt = pj.MediaFormatAudio()
        fmt.init(pj.PJMEDIA_FORMAT_PCM, rate, 1, 20000, 16)
        self.createPort("stream", fmt)

    def onFrameReceived(self, frame):
        # The bridge also hands silence to ports that only transmit. Without
        # this override the SWIG base method raises inside the media thread.
        pass

    def onFrameRequested(self, frame):
        # Runs on a PJMEDIA thread: no pjsua2 calls, and never raise into C++.
        try:
            chunk = self.buffer.take()
            frame.type = pj.PJMEDIA_FRAME_TYPE_AUDIO
            frame.buf = pj.ByteVector(chunk)
            frame.size = len(chunk)
        except Exception:  # noqa: BLE001, S110 - must not raise into C++
            pass


def add_headers(vector, lines):
    """'Name: value' lines into a SipHeaderVector."""
    for line in lines:
        name, sep, value = line.partition(":")
        if not sep or not name.strip() or "\n" in line or "\r" in line:
            raise ValueError("Header must be 'Name: value' without newlines")
        header = pj.SipHeader()
        header.hName, header.hValue = name.strip(), value.strip()
        vector.append(header)


def call_op(code=0, defaults=False):
    params = pj.CallOpParam(defaults)
    params.statusCode = code
    return params


class Call(pj.Call):
    def __init__(self, account, endpoint, call_id=pj.PJSUA_INVALID_ID, ref=None):
        super().__init__(account, call_id)
        self.endpoint = endpoint
        self.config = replace(account.config)
        self.ref = ref or uuid4().hex[:12]
        self.account_id = account.account_id
        self.pending = call_id != pj.PJSUA_INVALID_ID
        self.outgoing = not self.pending
        self.tsx_ids, self.tsx_count = {}, count(1)
        self.sent_tsx = None  # set by onCallTsxState while sendRequest() runs
        self.destination = None  # where to dial, until the INVITE has its route
        self.state = "INCOMING" if self.pending else "CALLING"
        self.held = False
        self.muted = False
        self.microphone_gain = self.speaker_gain = 1.0
        self.started = time.monotonic()
        self.answered_at = self.ended_at = self.error = None
        self.last = {}  # Call-ID, URIs, last SIP code and reason
        self.events = []
        self.dtmf = []
        self.native_streams = {}  # media index -> pjmedia_stream address
        self.dtmf_open = {}  # method -> its digit still sounding
        self.dtmf_sent = []
        self.digits_due = deque()  # (method, digits) that wait for their turn
        self.events_due = 0  # RFC 4733 digits PJMEDIA has not started
        self.events_end = 0.0  # when the last one it started is over
        self.tones_due = ""  # in-band digits still to sound
        self.tones_next = 0.0  # when the next one can start
        self.tones_polled = self.started
        self.rtp = pj.RtpCapture() if self.config.capture_rtp else None
        self.streams = {}  # "index:generation" -> latest snapshot
        self.generation = {}
        self.links = []  # bridge connections, also keeps them alive
        self.port = self.player = self.sink = None
        self.recording = None
        self.ending = None  # (ended_by, end_reason), once somebody ended it
        self.end_cause = None  # the Reason header of the BYE or CANCEL
        self.tx = []  # links of the current source (echo, mic, wav)
        self.speaker = None  # link to the playback device, when listening
        self.streams_out = []  # StreamPorts connected to this call (say)
        self.tones = None  # ToneGenerator for in-band DTMF
        # Outgoing calls only: is the far end a person, an IVR, an announcement?
        limits = {name: getattr(self.config, f"amd_{name}") for name in LIMITS}
        wanted = self.config.amd and not self.pending
        self.amd = Detector(TAP_RATE, **limits) if wanted else None
        self.taps = {}  # token -> callable(pcm bytes), called on the media thread
        self.plays = {}  # token -> AudioMediaPlayer sending a WAV into the call
        self.sounding = set()  # tokens of the plays that are not paused
        self.tap_port = None
        self.amd_seen = 0
        self.early_media = False  # audio flowed before the answer (183)

    def media_op(self, code=0):
        """CallOpParam offering this call's streams: audio, plus RTT text
        when Settings.text (PJSUA would offer text on every call)."""
        params = call_op(code, defaults=True)
        params.opt.audioCount, params.opt.videoCount = 1, 0
        params.opt.textCount = int(self.config.text)
        return params

    # -- PJSUA2 callbacks (always on the thread that runs libHandleEvents) --

    def identity(self, call_id=None):
        return {
            "account_id": self.account_id,
            "ref": self.ref,
            "call_id": call_id or self.last.get("call_id"),
        }

    def emit(self, kind, **fields):
        """A typed event of this call; kind is a CallEvents class."""
        self.endpoint.emit(kind, **{**self.identity(), **fields})

    def hangup(self, prm):
        """Every way we end a call: hang up, cancel, reject."""
        if self.ending is None and not self.ended_at:
            self.ending = ("local", self.end_kind())
        try:
            super().hangup(prm)
        except pj.Error:
            self.ending = None  # it goes on
            raise

    def end_kind(self):
        if self.answered_at:
            return "hangup"
        return "cancelled" if self.outgoing else "rejected"

    def who_ended(self, event, code):
        """(ended_by, end_reason) of a call that ended without hangup()."""
        source, message = None, None
        if event.type == pj.PJSIP_EVENT_TSX_STATE:
            state = event.body.tsxState
            source = state.type
            if source == pj.PJSIP_EVENT_RX_MSG:
                message = SipMessage("RX", "", "", state.src.rdata.wholeMsg)
        if message is not None:
            self.end_cause = message.headers.get("reason")
            if self.answered_at:
                return "remote", "hangup"
            return "remote", "rejected" if self.outgoing else "cancelled"
        if code == 487 and not self.outgoing:
            return "remote", "cancelled"  # the event is our 487, not their CANCEL
        if source == pj.PJSIP_EVENT_TRANSPORT_ERROR or code == 503:
            return "network", "transport"
        if source == pj.PJSIP_EVENT_TIMER or code == 408:
            return "network", "timeout"
        return "local", self.end_kind()  # e.g. replaced by a transfer

    def onCallSdpCreated(self, prm):
        names = codec_names(self.config.codec)
        prm.sdp.wholeSdp = keep_codecs(prm.sdp.wholeSdp, names)
        if self.destination:  # PJSUA reads the route next, maybe after STUN or TURN
            self.endpoint.set_route(self.account_id, self.destination)
            self.destination = None

    def onCallState(self, prm):
        info = self.getInfo()
        code = int(info.lastStatusCode)
        self.state = info.stateText
        self.last = {
            "call_id": info.callIdString,
            "local_uri": info.localUri,
            "remote_uri": info.remoteUri,
            "last_sip_code": code,
            "last_sip_reason": info.lastReason,
            "remote_offerer": bool(info.remOfferer),
            "connect_duration_ms": time_ms(info.connectDuration),
            "total_duration_ms": time_ms(info.totalDuration),
        }
        self.events.append(
            {
                "seconds": round(time.monotonic() - self.started, 3),
                "state": info.stateText,
                "sip_code": code,
                "reason": info.lastReason,
            }
        )
        if info.state == pj.PJSIP_INV_STATE_DISCONNECTED and not self.answered_at:
            self.amd_unanswered(code, info.lastReason)  # before StateChanged
        self.emit(
            C.StateChanged,
            state=info.stateText,
            code=code,
            reason=info.lastReason,
            call_id=info.callIdString,
            remote_uri=info.remoteUri,
        )
        if info.state == pj.PJSIP_INV_STATE_CONFIRMED and not self.answered_at:
            self.answered_at = time.monotonic()
            if self.amd is not None:
                self.amd.answered(
                    self.answered_at - self.started,
                    ringing=any(e["state"] == "EARLY" for e in self.events),
                    early_media=self.early_media,
                )
        elif info.state == pj.PJSIP_INV_STATE_DISCONNECTED:
            if self.ending is None:
                self.ending = self.who_ended(prm.e, code)
            self.ended_at = time.monotonic()
            # Drop this object now, while the PJSUA slot is still ours.
            self.endpoint.finish(self)

    def onCallMediaState(self, prm):
        try:
            # info.media is a view into CallInfo: keep `info` alive while
            # iterating, or the entries point to freed memory.
            info = self.getInfo()
            self.held = any(
                m.status == pj.PJSUA_CALL_MEDIA_LOCAL_HOLD for m in info.media
            )
            for media in info.media:
                self.emit(
                    C.MediaChanged,
                    held=self.held,
                    status=MEDIA_STATUS.get(media.status, str(media.status)),
                )
                if (
                    media.type == pj.PJMEDIA_TYPE_AUDIO
                    and media.status == pj.PJSUA_CALL_MEDIA_ACTIVE
                ):
                    audio = self.getAudioMedia(media.index)
                    if audio.getPortId() != self.port:  # new or re-created
                        # PJSIP dropped the old port's connections with it
                        self.links, self.tx, self.speaker = [], [], None
                        self.port = audio.getPortId()
                        self.wire(audio)
            self.sample("media_state")
        except pj.Error as exc:
            self.error = exc.info()

    def onCreateMediaTransport(self, prm):
        if self.rtp is not None:
            self.rtp.add(prm)

    def emit_rtp(self):
        """Hand over the packets copied since the last time."""
        if self.rtp is not None and (packets := read_packets(self.rtp.take())):
            self.emit(C.Rtp, packets=packets)

    def onStreamCreated(self, prm):
        # A re-INVITE can replace the stream at the same index. Generations
        # keep the counters of the old stream from being overwritten.
        index = int(prm.streamIdx)
        self.generation[index] = self.generation.get(index, 0) + 1
        self.native_streams[index] = int(prm.stream)  # valid until destroyed

    def onStreamDestroyed(self, prm):
        # Last chance to read the counters, e.g. when the peer hangs up.
        self.sample_stream(int(prm.streamIdx), "stream_destroyed")
        self.native_streams.pop(int(prm.streamIdx), None)
        self.end_digit("rfc4733")  # its end cannot come any more
        self.events_due = 0  # PJMEDIA drops them with the stream
        self.digits_due = deque(d for d in self.digits_due if d[0] != "rfc4733")
        # Its bridge port goes with it, and PJSIP reuses free numbers: the
        # next port can have this one's number and still needs wiring.
        self.port = None

    def onDtmfEvent(self, prm):
        # RFC 4733: once when the digit starts, updates, then its end with the
        # total duration (the end can be lost). SIP INFO: one event, the end.
        # One digit at a time per method; the methods can interleave.
        method = "info" if prm.method == pj.PJSUA_DTMF_METHOD_SIP_INFO else "rfc4733"
        if not prm.flags & DTMF_IS_UPDATE:
            self.end_digit(method)  # the end of the one before was lost
            entry = {"at": utc_now(), "digit": prm.digit, "method": method}
            self.dtmf_open[method] = {**entry, "duration_ms": None}
            self.dtmf.append(self.dtmf_open[method])
            self.emit(C.Dtmf, digit=prm.digit, method=method)
        if prm.flags & DTMF_IS_END:
            known = prm.duration != UNKNOWN_DTMF_DURATION
            self.end_digit(method, int(prm.duration) if known else None)

    def end_digit(self, method, duration=None):
        entry = self.dtmf_open.pop(method, None)
        if entry is not None:
            entry["duration_ms"] = duration
            self.emit(
                C.DtmfEnded, digit=entry["digit"], method=method, duration_ms=duration
            )

    def onCallTransferStatus(self, prm):
        self.emit(
            C.TransferStatus,
            code=prm.statusCode,
            reason=prm.reason,
            final=prm.finalNotify,
            success=200 <= prm.statusCode < 300,
        )

    def onCallTsxState(self, prm):
        # Do not retain native callback views beyond this callback.
        try:
            event = prm.e
            body = event.body
            state = body.tsxState
            tsx = state.tsx
            # Our own number: PJSIP gives the address of a finished
            # transaction to the next one, and the events of both would mix.
            address = int(tsx.pjTransaction or 0)
            request_id = self.tsx_ids.setdefault(address, next(self.tsx_count))
            if tsx.state == pj.PJSIP_TSX_STATE_TERMINATED:
                del self.tsx_ids[address]
            if self.sent_tsx == 0 and tsx.role == pj.PJSIP_ROLE_UAC:
                self.sent_tsx = request_id  # CALLING, inside send_request()
            self.emit(
                C.Transaction,
                method=tsx.method,
                code=tsx.statusCode,
                reason=tsx.statusText,
                request_id=request_id,
            )
        except (AttributeError, pj.Error):
            pass

    def onInstantMessage(self, prm):
        self.emit(
            C.Message,
            from_uri=prm.fromUri,
            content_type=prm.contentType,
            body=prm.msgBody,
        )

    def onCallRedirected(self, prm):
        # 3xx: follow only when asked to, like follow_redirects in httpx.
        follow = self.config.follow_redirects
        target = f"<{pj.redirectTarget(self.getId())}>"
        self.emit(C.Redirected, target=target, followed=follow)
        if follow and not self.config.by_route(target):
            pj.leaveRoute(self.getId())
        return pj.PJSIP_REDIRECT_ACCEPT if follow else pj.PJSIP_REDIRECT_STOP

    def onCallTransferRequest(self, prm):
        accepted = self.config.accept_transfers
        if accepted:
            prm.newCall = child = self.endpoint.child_call(self, incoming=False)
            child.destination = prm.dstUri
            self.endpoint.set_route(self.account_id, prm.dstUri)
            prm.opt.textCount = int(self.config.text)
        else:
            prm.statusCode = 603
        self.emit(C.TransferRequest, target=prm.dstUri, accepted=accepted)

    def onCallReplaceRequest(self, prm):
        prm.newCall = self.endpoint.child_call(self, incoming=True)
        prm.opt.textCount = int(self.config.text)

    def onCallRxText(self, prm):
        self.emit(C.Text, text=prm.text)

    def onCallRxReinvite(self, prm):
        self.emit(C.Reinvite, has_offer=prm.offer is not None)

    # -- audio --

    def connect(self, source, sink):
        source.startTransmit(sink)
        link = (source, sink)
        self.links.append(link)
        recording = self.recording_into(sink)
        if recording is not None:  # what the call sends is recorded too
            source.startTransmit(recording.sent)
        return link

    def recording_into(self, sink):
        """The Recording, when it keeps both directions, of the call (this one,
        or the other of a conference) that sends what reaches `sink`."""
        port = sink.getPortId()
        for call in (self, *self.endpoint.calls.values()):
            if call.port == port and call.recording and call.recording.sent:
                return call.recording
        return None

    def wire(self, audio):
        config = self.config
        self.early_media = self.early_media or self.state == "EARLY"
        # The call must stay connected to something: PJSIP closes an idle
        # sound device after 1 s, and the media clock (and all RTP) with it.
        if self.sink is None:
            self.sink = pj.AudioMediaPort()  # plain C++ port, no Python callback
            fmt = pj.MediaFormatAudio()
            fmt.init(pj.PJMEDIA_FORMAT_PCM, 8000, 1, 20000, 16)
            self.sink.createPort("sink", fmt)
        self.connect(audio, self.sink)
        if config.record:  # before the sources, so it has what they send
            self.connect(audio, self.record_sink())
        self.connect_source(audio)
        if config.speaker:
            self.speaker = self.connect(audio, self.devices().getPlaybackDevMedia())
        for stream in self.streams_out:
            self.connect(stream, audio)
        if self.tones is not None:
            self.connect(self.tones, audio)
        for token in self.sounding:
            self.connect(self.plays[token], audio)
        self.retap(audio)
        self.apply_gain()

    def audio(self):
        """The call's port in the conference bridge; the call must be live."""
        return self.getAudioMedia(-1)

    def levels(self):
        """Audio level now, 0 to 100: rx from the far end, tx sent to it."""
        audio = self.audio()
        # PJSUA2 names them from the bridge port's side, the other way round.
        return {"rx": int(audio.getTxLevel()), "tx": int(audio.getRxLevel())}

    @staticmethod
    def devices():
        return pj.Endpoint.instance().audDevManager()

    def connect_source(self, audio):
        """What this call transmits: silent (nothing), echo, mic or wav."""
        config = self.config
        if config.media == "echo":  # received audio goes back out
            self.tx.append(self.connect(audio, audio))
        elif config.media == "mic":
            self.tx.append(self.connect(self.devices().getCaptureDevMedia(), audio))
        elif config.media == "wav":
            if self.player is None:
                self.player = pj.AudioMediaPlayer()
                options = 0 if config.wav_loop else pj.PJMEDIA_FILE_NO_LOOP
                self.player.createPlayer(str(config.wav), options)
            self.tx.append(self.connect(self.player, audio))

    def unlink(self, links):
        for source, sink in links:
            if not self.ended_at:
                recording = self.recording_into(sink)
                try:
                    if recording is not None:
                        source.stopTransmit(recording.sent)
                    source.stopTransmit(sink)
                except pj.Error:
                    pass
        gone = {id(link) for link in links}
        self.links = [link for link in self.links if id(link) not in gone]

    def set_source(self, media, wav=None, loop=False):
        """Change what the call transmits while it runs."""
        audio = self.audio()
        self.unlink(self.tx)
        destroy_native(self.player)
        self.tx, self.player = [], None
        self.config = replace(
            self.config, media=media, wav=wav or self.config.wav, wav_loop=loop
        )
        if media == "mic":
            self.endpoint.setup_audio(self.config)  # the sound card may be needed now
        self.connect_source(audio)

    def set_speaker(self, enabled):
        """Play the received audio on the speaker (or stop)."""
        audio = self.audio()
        self.config = replace(self.config, speaker=enabled)
        if self.speaker is not None:
            self.unlink([self.speaker])
            self.speaker = None
        if enabled:
            self.endpoint.setup_audio(self.config)
            self.speaker = self.connect(audio, self.devices().getPlaybackDevMedia())

    def open_stream(self, rate=8000):
        """A StreamPort connected to this call; returns its StreamBuffer."""
        audio = self.audio()  # raises when there is none: nothing left behind
        stream = StreamPort(rate)
        self.streams_out.append(stream)
        self.connect(stream, audio)
        return stream.buffer  # the port itself stays on this thread

    def close_stream(self, buffer):
        for stream in [s for s in self.streams_out if s.buffer is buffer]:
            self.unlink([link for link in self.links if link[0] is stream])
            self.streams_out.remove(stream)
            destroy_native(stream)

    def play_digits(self, digits, on_ms=INBAND_MS, off_ms=INBAND_GAP_MS):
        """In-band DTMF: the tones themselves, inside the audio."""
        audio = self.audio()
        if self.tones is None:
            self.tones = pj.ToneGenerator()
            self.tones.createToneGenerator(8000, 1)
            self.connect(self.tones, audio)
        sequence = pj.ToneDigitVector()
        for digit in digits:
            tone = pj.ToneDigit()
            tone.digit, tone.on_msec, tone.off_msec, tone.volume = (
                digit,
                on_ms,
                off_ms,
                0,
            )
            sequence.append(tone)
        self.tones.playDigits(sequence)

    def rewire(self):
        """Apply a media change to audio already flowing (e.g. since a 183)."""
        if self.port is None or self.ended_at:
            return
        self.unlink(self.links[::-1])
        self.tx, self.speaker = [], None
        destroy_native(self.player)
        self.player = None  # a new WAV, or none, starts from the beginning
        self.wire(self.getAudioMedia(-1))

    def apply_gain(self):
        if self.port is None or self.ended_at:
            return
        audio = self.getAudioMedia(-1)
        # Rx: bridge -> call (microphone); Tx: call -> bridge (speaker).
        audio.adjustRxLevel(0 if self.muted else self.microphone_gain)
        audio.adjustTxLevel(self.speaker_gain)
        if self.recording and self.recording.sent:
            # a muted call records silence as sent
            level = 0 if self.muted else self.microphone_gain
            self.recording.sent.adjustRxLevel(level)

    def record_sink(self):
        """The port that records what is received, opening the file of
        config.record if needed."""
        if self.recording is None:
            self.recording = Recording(self.config.record, self.config.record_mix)
        return self.recording.received

    def close_recorder(self):
        """Finish the file. Its links must be gone, or the call over."""
        recording, self.recording = self.recording, None
        if recording is not None:
            destroy_native(recording.received)
            destroy_native(recording.sent)
            recording.close()

    def set_recording(self, path, mix="received"):
        if self.port is None:
            raise RuntimeError("No active audio stream")
        if mix not in RECORD_MIXES:
            raise ValueError(f"mix must be one of {', '.join(RECORD_MIXES)}")
        if self.recording is not None:
            sink = self.recording.received
            self.unlink([link for link in self.links if link[1] is sink])
        self.close_recorder()
        path = str(path) if path else None
        self.config = replace(self.config, record=path, record_mix=mix)
        if not path:
            return
        self.connect(self.audio(), self.record_sink())
        if self.recording and self.recording.sent:  # what is already being sent
            for call in self.endpoint.calls.values():
                for source, sink in call.links:
                    if sink.getPortId() == self.port:
                        source.startTransmit(self.recording.sent)
            self.apply_gain()

    def set_amd_limits(self, limits):
        """amd_* limits for this call only; Settings validates them."""
        self.config = replace(self.config, **limits)
        if self.amd is not None:
            self.amd.configure(
                **{name: getattr(self.config, f"amd_{name}") for name in LIMITS}
            )

    def amd_unanswered(self, code, reason):
        """A failure before the answer may follow an announcement in early
        media: let the detector judge it, and emit what it says now."""
        if self.amd is not None:
            self.amd.unanswered(code, reason)
            self.emit_amd()  # no retap(): the media is going away

    def poll_amd(self):
        """Emit new AMD decisions; detach the port once it is done.

        Called from the thread that runs libHandleEvents().
        """
        if self.amd is None:
            return
        self.emit_amd()
        if self.amd.done and self.tap_port is not None:
            self.retap()

    def emit_amd(self):
        """A Call.Amd event for a decision not emitted yet."""
        if self.amd is None or self.amd.version == self.amd_seen:
            return
        self.amd_seen = self.amd.version
        if self.amd.result is not None:
            self.emit(C.Amd, amd=Amd.parse(self.amd.result))

    # -- extra audio into the call (e.g. text-to-speech) --

    def play(self, path, loop=False, start=0):
        """A WAV to send, mixed with the call's media, from sample `start`.
        Returns a token; pause_play(token, False) starts it."""
        player = pj.AudioMediaPlayer()
        player.createPlayer(str(path), 0 if loop else pj.PJMEDIA_FILE_NO_LOOP)
        token = next(_tokens)
        self.plays[token] = player
        if start:
            player.setPos(start)
        return token

    def pause_play(self, token, paused):
        """The bridge reads a player only while something listens to it, so
        an unlinked one keeps its place in the file."""
        player = self.plays.get(token)
        if player is None:
            return
        self.unlink([link for link in self.links if link[0] is player])
        self.sounding.discard(token)
        if not paused and not self.ended_at:
            self.sounding.add(token)  # wire() connects it to a new port
            if self.port is not None:
                self.connect(player, self.audio())

    def stop_play(self, token):
        self.pause_play(token, True)
        destroy_native(self.plays.pop(token, None))

    # -- received audio to Python --

    def add_tap(self, consumer):
        """Call consumer(pcm) for every received 20 ms frame (8 kHz, 16-bit
        mono) on a media thread. Returns a token for remove_tap()."""
        token = next(_tokens)
        self.taps[token] = consumer
        self.retap()
        return token

    def remove_tap(self, token):
        self.taps.pop(token, None)
        self.retap()

    def retap(self, audio=None):
        """Connect the tap port while something consumes it; detach it after."""
        consumers = list(self.taps.values())
        if self.amd is not None and not self.amd.done:
            consumers.append(self.amd.feed)
        port = self.tap_port
        connected = port is not None and any(t is port for _, t in self.links)
        if consumers and not self.ended_at and (audio or self.port is not None):
            if port is None:
                port = self.tap_port = TapPort()
            port.consumers = consumers
            if not connected:
                self.connect(audio or self.getAudioMedia(-1), port)
        elif port is not None:
            port.consumers = []
            self.unlink([link for link in self.links if link[1] is port])
            self.tap_port = None
            destroy_native(port)

    def release_media(self):
        """Disconnect the bridge, then drop the player and recorder.

        Only while the call is alive: once it has ended PJSIP has already
        removed its port, and disconnecting a removed port logs "Remove
        port ... PJ_EINVAL" on some builds and aborts on others.
        """
        self.unlink(self.links[::-1])
        for port in [self.tap_port, *self.streams_out]:
            destroy_native(port)
        for player in [self.player, *self.plays.values()]:
            destroy_native(player)
        self.close_recorder()
        self.player = self.tap_port = self.sink = None
        self.tones, self.speaker, self.tx = None, None, []
        self.plays.clear()
        self.sounding.clear()
        self.streams_out.clear()
        gc.collect()

    # -- actions: called on the engine thread --

    def accept(self, code=200):
        """Answer: 1xx keeps it ringing (183 = early media), 2xx connects."""
        if not 100 <= code <= 299:
            raise ValueError("Use accept for 1xx/2xx, reject for rejection")
        if not self.pending:
            raise RuntimeError("No incoming call")
        if code >= 200:
            self.endpoint.setup_audio(self.config)
            self.pending = False
        self.answer(self.media_op(code))

    def reject(self, code=486):
        if not 300 <= code <= 699:
            raise ValueError("Rejection must be 300..699")
        if not self.pending:
            raise RuntimeError("No incoming call")
        self.hangup(call_op(code))

    def end(self):
        self.hangup(call_op())

    def configure(self, changes):
        """Media of an incoming call, before it is answered."""
        if not self.pending:
            raise RuntimeError("Media can only change before answering")
        allowed = ("media", "wav", "speaker", "record", "record_mix")
        if set(changes) - set(allowed):
            raise ValueError(f"Only these can change: {', '.join(allowed)}")
        self.config = replace(self.config, **changes)
        self.rewire()  # early media (183) may already be flowing

    def send_dtmf(self, digits, method="rfc4733"):
        if not digits or set(digits) - DTMF_DIGITS:
            raise ValueError("DTMF accepts only 0-9, *, #, A-D")
        match method:
            case "inband" | "rfc4733":
                if self.digits_due or self.digits_covered(method):
                    self.digits_due.append((method, digits))  # poll_digits()
                else:
                    self.start_digits(method, digits)
            case "info":  # one request per digit, all at once
                params = pj.CallSendDtmfParam()
                params.method, params.digits = pj.PJSUA_DTMF_METHOD_SIP_INFO, digits
                params.duration = INFO_MS
                self.sendDtmf(params)
                for digit in digits:
                    self.digit_sent(digit, method, INFO_MS)
            case _:
                raise ValueError("DTMF method must be rfc4733, info or inband")

    def digits_covered(self, method):
        """The other method is still going out. RTP events replace the audio,
        so the tones that meet them are lost."""
        now = time.monotonic()
        if method == "inband":
            return self.events_due > 0 or now < self.events_end
        return bool(self.tones_due) or now < self.tones_next

    def start_digits(self, method, digits):
        if method == "inband":
            self.play_digits(digits)
            self.tones_next = max(self.tones_next, time.monotonic())
            self.tones_due += digits
        else:
            self.dialDtmf(digits)  # PJMEDIA logs each one: Endpoint.stream_log
            self.events_due += len(digits)

    def event_sent(self, digit):
        """PJMEDIA started an RFC 4733 digit. It ends on a whole packet, and
        two more repeat the end."""
        self.events_due = max(self.events_due - 1, 0)
        ptime = next(reversed(self.streams.values()), {}).get("ptime_ms") or 20
        length = RFC4733_MS + 3 * ptime + INBAND_GAP_MS
        self.events_end = time.monotonic() + length / 1000
        self.digit_sent(digit, "rfc4733", RFC4733_MS)

    def digit_sent(self, digit, method, duration, late=0.0):
        """A digit started to go out, `late` seconds ago."""
        fields = {"digit": digit, "method": method, "duration_ms": duration}
        self.dtmf_sent.append({"at": utc_now(late), **fields})
        self.emit(C.DtmfSent, at=time.time() - late, **fields)

    def poll_digits(self):
        """Report the in-band digits that have started to sound, and start the
        ones whose turn has come. The generator tells nobody: timed by our
        clock, which stops with it on hold."""
        now = time.monotonic()
        since, self.tones_polled = self.tones_polled, now
        if self.port is None:
            self.tones_next += now - since
            return
        while self.tones_due and self.tones_next <= now and not self.ended_at:
            digit, self.tones_due = self.tones_due[0], self.tones_due[1:]
            late = now - self.tones_next  # this thread may have been busy
            self.tones_next += (INBAND_MS + INBAND_GAP_MS) / 1000
            self.digit_sent(digit, "inband", INBAND_MS, late)
        while self.digits_due and not self.ended_at:
            if self.digits_covered(self.digits_due[0][0]):
                return
            try:
                self.start_digits(*self.digits_due.popleft())
            except pj.Error as exc:  # nobody waits for it: a Warning
                self.error = exc.info()

    def hold(self):
        self.setHold(call_op())

    def unhold(self):
        params = self.media_op()
        params.opt.flag = pj.PJSUA_CALL_UNHOLD
        self.reinvite(params)

    def transfer(self, target):
        self.xfer(self.config.uri(target), call_op())

    def transfer_to(self, other):
        """Attended transfer: our peer goes to `other`'s peer (Replaces)."""
        if other is self:
            raise ValueError("Attended transfer needs two different calls")
        self.xferReplaces(other, call_op())

    def conference(self, other, enabled=True):
        if other is self:
            raise ValueError("Conference needs two different calls")
        a, b = self.getAudioMedia(-1), other.getAudioMedia(-1)
        if enabled:
            self.connect(a, b)
            other.connect(b, a)
            return
        # getAudioMedia() returns new objects: compare the bridge port IDs
        self.unlink(
            [link for link in self.links if link[1].getPortId() == b.getPortId()]
        )
        other.unlink(
            [link for link in other.links if link[1].getPortId() == a.getPortId()]
        )

    def mute(self, enabled=True):
        self.muted = enabled
        self.apply_gain()

    def gain(self, microphone=1.0, speaker=1.0):
        if not all(0 <= value <= 4 for value in (microphone, speaker)):
            raise ValueError("Gain must be between 0 and 4")
        self.microphone_gain, self.speaker_gain = microphone, speaker
        self.apply_gain()

    def send_request(self, method, headers=(), body="", content_type=""):
        """In-dialog request (INFO...). Returns its id: the request_id of the
        Transaction events of its responses."""
        params = pj.CallSendRequestParam()
        params.method = method.upper()
        add_headers(params.txOption.headers, headers)
        if body:
            params.txOption.contentType = content_type or "text/plain"
            params.txOption.msgBody = body
        self.sent_tsx = 0
        try:
            self.sendRequest(params)
            return self.sent_tsx
        finally:
            self.sent_tsx = None

    def refresh(self):
        """UPDATE: refresh the session without a re-INVITE."""
        self.update(self.media_op())

    def send_text(self, text):
        """RTT (RFC 4103): text sent as typed, over the call's text stream."""
        if not self.config.text:
            raise RuntimeError("RTT is off: Settings(text=True)")
        params = pj.CallSendTextParam()
        params.text = text
        self.sendText(params)

    def describe(self, media=True):
        """PJSUA's text dump: dialog, SDP, media per stream."""
        return self.dump(media, "  ")

    # -- statistics --

    def sample_stream(self, index, source):
        try:
            stream_stat = self.getStreamStat(index)
            stat = stream_stat.rtcp
            info = self.getStreamInfo(index)
        except pj.Error:
            return  # the stream is already gone
        generation = self.generation.get(index, 0)
        try:
            transport = self.getMedTransportInfo(index)
            local_rtp, source_rtp = transport.localRtpName, transport.srcRtpName
            source_rtcp = transport.srcRtcpName
        except pj.Error:
            local_rtp = source_rtp = source_rtcp = ""
        rx, rtt = direction(stat.rxStat), millis(stat.rttUsec)
        jbuf = stream_stat.jbuf
        native = self.native_streams.get(index, 0)
        self.streams[f"{index}:{generation}"] = {
            "media_index": index,
            "generation": generation,
            "sampled_at": utc_now(),
            "sample_source": source,
            "codec": info.codecName,
            "clock_rate_hz": int(info.codecClockRate),
            **codec_setting(info.audCodecParam),
            "direction": DIRECTIONS.get(int(info.dir), str(info.dir)),
            "tx_pt": int(info.txPt),
            "rx_pt": int(info.rxPt),
            "tx_dtmf_pt": int(info.audTxEventPt),  # -1: no telephone-event
            "rx_dtmf_pt": int(info.audRxEventPt),
            "ssrc": ssrc(pj.streamSsrc(native, False)),
            "peer_ssrc": ssrc(pj.streamSsrc(native, True)),
            "peer_cname": stat.peerSdes.cname or None,  # after its first RTCP
            "remote_rtp": info.remoteRtpAddress,
            "remote_rtcp": info.remoteRtcpAddress,
            "local_rtp": local_rtp,
            "source_rtp": source_rtp,
            "source_rtcp": source_rtcp,
            "tx": direction(stat.txStat),
            "rx": rx,
            "rx_ipdv_ms": millis(stat.rxIpdvUsec),
            "rx_raw_jitter_ms": millis(stat.rxRawJitterUsec),
            "rtt_ms": rtt,
            "jitter_buffer": jitter_buffer(jbuf),
            "xr": xr(pj.streamXr(native, False)),  # what we measured and sent
            "peer_xr": xr(pj.streamXr(native, True)),  # what the far end reported
            "mos_estimated": estimate_mos(rx, rtt)
            if info.codecName.upper() in ("PCMA", "PCMU")
            else None,
        }

    def sample(self, source="periodic"):
        # Without a native call ID (failed makeCall), getInfo() would abort
        # the process instead of raising.
        if self.ended_at or self.getId() < 0:
            return
        try:
            info = self.getInfo()
            for media in info.media:
                if media.type == pj.PJMEDIA_TYPE_AUDIO:
                    self.sample_stream(int(media.index), source)
        except pj.Error:
            pass

    def report(self):
        first = {e["state"]: e["seconds"] for e in reversed(self.events)}
        end = self.ended_at or time.monotonic()
        return {
            "account_id": self.account_id,
            "call_ref": self.ref,
            **self.last,
            "answered": self.answered_at is not None,
            "first_early_state_seconds": first.get("EARLY"),
            "answer_time_seconds": first.get("CONFIRMED"),
            # post-dial delay: INVITE sent to ringing (or answered at once)
            "pdd_seconds": first.get("EARLY", first.get("CONFIRMED"))
            if self.outgoing
            else None,
            "ended_by": self.ending[0] if self.ending else None,
            "end_reason": self.ending[1] if self.ending else None,
            "end_cause": self.end_cause,
            "connected_seconds": (
                round(end - self.answered_at, 3) if self.answered_at else 0
            ),
            "events": self.events,
            "dtmf_received": self.dtmf,
            "dtmf_sent": self.dtmf_sent,
            "amd": self.amd.result if self.amd else None,
            "streams": list(self.streams.values()),
        }
