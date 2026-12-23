"""Endpoint, accounts and calls. Every operation runs on the engine thread."""

from __future__ import annotations

import collections
import contextlib
import ctypes
import gc
import os
import re
import ssl
import sys
import time
from dataclasses import replace
from itertools import count

from .._native import pjsua2 as pj
from ..events import CallEvents as C
from ..events import PhoneEvents as P
from ..models import Report
from .account import Account
from .call import RFC4733_MS, Call, add_headers, destroy_native
from .config import (
    DEVICES,
    MAX_ACCOUNTS,
    MEDIA_PORTS_PER_CALL,
    NEXT_CALL,
    PRACK,
    SESSION_TIMER,
)
from .profiles import ENDPOINT_FIELDS
from .publishing import Publishing
from .recording import Recording
from .renewals import Renewals
from .sdp import codec_names
from .sip import dialog_state, parse_trace

DEFAULT_CAPTURE, DEFAULT_PLAYBACK = -1, -2
UNPUBLISH_WAIT = 1  # s, for the server to answer the last PUBLISH of an account
CLOSING_LINES = 20  # of PJSIP's log kept while it closes
LOST_DIRECTION = {1: "capture", 2: "playback"}  # pjmedia_dir
# create_dtmf_payload() in PJMEDIA's stream.c; Windows prints %p without 0x
SENT_DIGIT = re.compile(r"\bstrm(?:0x)?([0-9A-Fa-f]+).*Sending DTMF digit id (.)")


@contextlib.contextmanager
def quiet_stdout():
    """Drop what C code writes to stdout: libCreate() prints pjlib's start-up
    log there, before the LogWriter is installed by libInit()."""
    # Windows: the C runtime PJSIP links against (/MD) is the UCRT
    libc = ctypes.cdll.ucrtbase if sys.platform == "win32" else ctypes.CDLL(None)
    libc.fflush(None)
    saved, devnull = os.dup(1), os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    try:
        yield
    finally:
        libc.fflush(None)
        os.dup2(saved, 1)
        os.close(saved)
        os.close(devnull)


def check_devices(count, capture, playback):
    """PJSUA takes any device index and then sends silence: check it."""
    for name, index in (("capture_device", capture), ("playback_device", playback)):
        if index is not None and not 0 <= index < count:
            raise ValueError(
                f"{name}={index}: no such audio device (see simple-phone devices)"
            )


class LogWriter(pj.LogWriter):
    def __init__(self, endpoint):
        super().__init__()
        self.endpoint: Endpoint | None = endpoint

    def write(self, entry):
        endpoint = self.endpoint
        if endpoint is None:
            return
        try:
            msg = parse_trace(entry.msg)
            if msg is not None:
                identity = endpoint.sip_identity(msg)
                kind = C.Sip if identity["ref"] else P.Sip
                endpoint.emit(kind, message=msg, call_id=msg.call_id, **identity)
                if msg.cseq_method == "PUBLISH":
                    endpoint.publishing.message(msg)
                blf = dialog_state(msg)
                if blf is not None:
                    uri, state, body = blf
                    owner = identity["account_id"] or endpoint.config.account_id
                    endpoint.emit(
                        P.DialogState, uri=uri, state=state, body=body, account_id=owner
                    )
            else:
                endpoint.stream_log(entry.msg)
                endpoint.publish_log(entry.msg)
                endpoint.renewals.log(entry.msg)
            if endpoint.closing is not None:
                endpoint.closing.append(entry.msg.rstrip("\n"))
            if entry.level <= endpoint.config.log_level:
                endpoint.emit(P.Log, level=entry.level, text=entry.msg.rstrip("\n"))
        except Exception:  # noqa: BLE001, S110 - boundary reports errors without stopping callbacks/workers
            pass


class Library(pj.Endpoint):
    """pj.Endpoint with the callbacks that belong to no account."""

    def __init__(self, endpoint):
        super().__init__()
        self.endpoint: Endpoint | None = endpoint

    def onRejectedIncomingCall(self, prm):
        endpoint = self.endpoint
        if endpoint is None:
            return
        # The account the INVITE was for (its To), else the first one.
        owner = next(
            (
                a.account_id
                for a in endpoint.accounts.values()
                if f"sip:{a.config.user}@" in prm.localInfo
            ),
            endpoint.config.account_id,
        )
        endpoint.emit(
            P.Rejected,
            code=prm.statusCode,
            reason=prm.reason,
            remote_uri=prm.remoteInfo,
            call_id=prm.callId,
            account_id=owner,
        )

    def onMediaEvent(self, prm):
        # PJSUA2 posts it to the engine thread: the sound card is gone.
        if self.endpoint is None or prm.ev.type != pj.PJMEDIA_EVENT_AUD_DEV_ERROR:
            return
        error = prm.ev.data.audDevError
        self.endpoint.device_lost(int(error.dir), int(error.status))

    def onNatDetectionComplete(self, prm):
        if self.endpoint is not None:
            self.endpoint.emit(
                P.Nat, type=prm.natTypeName, ok=prm.status == 0, reason=prm.reason
            )


class Endpoint:
    def __init__(self, config, listener=None):
        self.config = config
        self.listener = listener or (lambda event: None)
        self._lib: Library | None = Library(self)
        self.writer: LogWriter | None = LogWriter(self)
        self.closed_ports = set()  # SIP ports of the accounts already closed
        self.accounts = {}
        self.calls = {}
        self.audio = None
        self.lost_device = False  # fell back to the null device
        self.local_players = {}  # token: AudioMediaPlayer on the speaker
        self.local_recordings = {}  # token: Recording of the microphone
        self._local_tokens = count(1)
        self.created = False
        self.publishing = Publishing(self.accounts)
        self.renewals = Renewals(self.accounts, self.routed)
        self.off_route = []  # accounts with the routes aside
        self.closing = None  # PJSIP's last log lines, once it is closing
        self.dialogs: dict[tuple[str, str], str | None] = {}
        self.dialing: str | None = None

    @property
    def lib(self) -> Library:
        """The PJSUA2 library object (a native singleton)."""
        if self._lib is None:
            raise RuntimeError("Endpoint has been destroyed")
        return self._lib

    @property
    def account(self):
        return self.accounts.get(self.config.account_id) or next(
            iter(self.accounts.values()), None
        )

    def emit(self, kind, **fields):
        """Create a typed event (kind: a CallEvents/PhoneEvents class)."""
        fields.setdefault("account_id", self.config.account_id)
        self.listener(kind(**fields))

    def warn(self, text, **identity):
        self.emit(P.Warning, text=text, **identity)

    def stream_log(self, text):
        """PJMEDIA queues the RFC 4733 digits, and only its log tells when each
        one starts to go out. The sender's name has the stream's address."""
        found = SENT_DIGIT.search(text)
        if found is None:
            return
        stream = int(found[1], 16)
        for call in self.calls.values():
            if stream in call.native_streams.values():
                call.digit_sent(found[2], "rfc4733", RFC4733_MS)

    def publish_log(self, text):
        failure = self.publishing.failure(text)
        if failure is not None:
            account_id, code, reason = failure
            self.emit(P.PublishFailed, code=code, reason=reason, account_id=account_id)

    def sip_identity(self, msg):
        """Resolve the local leg, including two local accounts sharing a Call-ID."""
        owner, ref = self._leg(msg, self._local_owner(msg))
        if msg.call_id and owner is not None:
            self.dialogs[(owner, msg.call_id)] = ref
            if len(self.dialogs) > 2000:
                self.dialogs.pop(next(iter(self.dialogs)))
        return {"account_id": owner, "ref": ref}

    def _local_owner(self, msg):
        """The one local account named in our side's From (or To), or None."""
        local_header = "from" if (msg.is_request == (msg.direction == "TX")) else "to"
        match = re.search(
            r"sips?:([^@<>;\s]+)@([^:;>\s]+)", msg.headers.get(local_header, "")
        )
        if not match:
            return None
        owners = [
            a.account_id
            for a in self.accounts.values()
            if a.config.user == match[1] and a.config.domain.lower() == match[2].lower()
        ]
        return owners[0] if len(owners) == 1 else None

    def _leg(self, msg, owner):
        """(account_id, call ref) of a message; `owner` may be None (unknown)."""
        incoming_invite = msg.direction == "RX" and msg.method == "INVITE"
        if msg.direction == "TX" and msg.method == "INVITE":
            pending = self.calls.get(self.dialing)
            if pending is not None:
                return pending.account_id, pending.ref
        calls = [
            c
            for c in self.calls.values()
            if c.last.get("call_id") == msg.call_id
            and (owner is None or c.account_id == owner)
        ]
        untagged = incoming_invite and ";tag=" not in msg.headers.get("to", "")
        if len(calls) == 1 and (owner is not None or not untagged):
            return calls[0].account_id, calls[0].ref
        if owner is not None:
            return owner, self.dialogs.get((owner, msg.call_id))
        known = [
            (account, ref)
            for (account, call_id), ref in self.dialogs.items()
            if call_id == msg.call_id
        ]
        if len(known) == 1 and not incoming_invite:
            return known[0]
        return None, None

    def __enter__(self):
        try:
            opt = self.config
            with quiet_stdout():
                self.lib.libCreate()
            self.created = True
            # process-wide in PJSIP: set on every start, so none leaks over
            pj.setCompactForm(opt.compact_headers)
            config = pj.EpConfig()
            config.uaConfig.threadCnt = 0
            config.uaConfig.mainThreadOnly = True
            config.uaConfig.maxCalls = opt.max_calls
            # conference bridge slots: each call can hold several ports
            config.medConfig.maxMediaPorts = opt.max_calls * MEDIA_PORTS_PER_CALL + 16
            if opt.user_agent:
                config.uaConfig.userAgent = opt.user_agent
            for server in opt.stun_servers:
                config.uaConfig.stunServer.append(server)
            config.logConfig.writer = self.writer
            config.logConfig.level = config.logConfig.consoleLevel = max(
                opt.log_level, 4
            )
            config.medConfig.noVad = not opt.vad
            config.medConfig.ptime = opt.ptime
            config.medConfig.jbInit = opt.jb_init_ms
            config.medConfig.jbMax = opt.jb_max_ms
            config.medConfig.rxDropPct = opt.rx_drop_pct
            config.medConfig.txDropPct = opt.tx_drop_pct
            config.medConfig.ecTailLen = opt.ec_tail
            self.lib.libInit(config)
            # process-wide too: always set, so none leaks to the next phone
            pj.setSipTimers(
                opt.sip_t1_ms, opt.sip_t2_ms, opt.sip_t4_ms, opt.sip_timeout_ms
            )
            pj.routeIncomingByTransport()
            self.transport_id = self.create_transport(opt) if opt.user else None
            self.lib.libStart()
            self.setup_audio()
            for codec in self.lib.codecEnum2():
                self.lib.codecSetPriority(codec.codecId, 0)
            self.enable_codecs(opt.codec)
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *exc):
        if not self.created:
            return
        # what PJSIP says while it closes, for the warning of a slow close
        self.closing = collections.deque(maxlen=CLOSING_LINES)
        try:
            # Each step runs in its own method so no local keeps a native
            # object alive past gc.collect().
            self._end_calls()
            for token in list(self.local_players):
                self.stop_local(token)
            for token in list(self.local_recordings):
                self.stop_local_recording(token)
            gc.collect()
            self._close_accounts()
            gc.collect()
        finally:
            self.lib.libDestroy()
            self.created = False
            # Endpoint is a native singleton. libDestroy alone does not delete
            # the C++ object; break the writer/endpoint cycle before another start.
            if self._lib is not None:
                self._lib.endpoint = None
            self._lib = None
            if self.writer is not None:
                self.writer.endpoint = None
            self.writer = None

    def _end_calls(self, wait=5):
        """Hang up every call and give them `wait` seconds to end."""
        for call in list(self.calls.values()):
            call.release_media()
            if not call.ended_at and call.getId() >= 0:
                try:
                    call.hangup(pj.CallOpParam())
                except pj.Error as error:
                    self.warn(error.info())
        deadline = time.monotonic() + wait
        while (
            any(not c.ended_at for c in self.calls.values())
            and time.monotonic() < deadline
        ):
            self.poll()
        self.calls.clear()

    def _close_accounts(self):
        """Drop buddies, unregister and shut down every account."""
        for account in self.accounts.values():
            try:
                account.drop_buddies()
                if account.registered:
                    account.setRegistration(False)
                    self.poll(0.1)
                account.shutdown()
            except pj.Error as error:
                self.warn(error.info())
        self.accounts.clear()

    def poll(self, seconds=0.0, step_ms=50):
        deadline = time.monotonic() + seconds
        while True:
            self.lib.libHandleEvents(step_ms)
            self.restore_routes()  # what the callbacks put aside
            self.publishing.poll()
            self.renewals.poll()
            if time.monotonic() >= deadline:
                return

    def setup_audio(self, opt=None):
        opt = opt or self.config
        live = [c.config for c in self.calls.values() if not c.ended_at]
        mic = (
            opt.media == "mic"
            or any(c.media == "mic" for c in live)
            or bool(self.local_recordings)
        )
        needs_card = (
            mic
            or opt.speaker
            or any(c.speaker for c in live)
            or bool(self.local_players)
        )
        capture, playback = self.config.capture_device, self.config.playback_device
        if self.lost_device:  # until configure() chooses a device again
            needs_card = False
        wanted = (needs_card, mic, capture, playback) if needs_card else (False,)
        if wanted == self.audio:
            return
        devices = self.lib.audDevManager()
        self.audio = None  # unknown, if what follows fails
        if not needs_card:
            devices.setNullDev()
        else:
            # without a mic in use, open only the speaker (no "mic in use")
            devices.setSndDevMode(0 if mic else pj.PJSUA_SND_DEV_SPEAKER_ONLY)
            check_devices(devices.getDevCount(), capture, playback)
            devices.setCaptureDev(DEFAULT_CAPTURE if capture is None else capture)
            devices.setPlaybackDev(DEFAULT_PLAYBACK if playback is None else playback)
        self.audio = wanted

    def device_lost(self, direction, status):
        """The sound card failed (unplugged...). The null device takes over:
        it keeps the media clock, so RTP and recordings of the calls go on."""
        if not (self.audio and self.audio[0]):
            return  # the other direction already reported it
        self.lost_device = True
        self.setup_audio()
        self.emit(
            P.DeviceLost,
            direction=LOST_DIRECTION.get(direction, "both"),
            reason=self.lib.utilStrError(status),
        )

    def use_devices(self, changes):
        """Another capture or playback device, for every account. At once if
        the card is in use; on failure the old devices come back."""
        old = {key: getattr(self.config, key) for key in changes}
        new = {**{key: getattr(self.config, key) for key in DEVICES}, **changes}
        count = self.lib.audDevManager().getDevCount()
        check_devices(count, new["capture_device"], new["playback_device"])
        was_lost, self.lost_device = self.lost_device, False
        self.set_devices(changes)
        try:
            self.setup_audio()
        except pj.Error:
            self.set_devices(old)
            self.lost_device = was_lost
            self.setup_audio()
            raise

    def set_devices(self, values):
        for config in (self.config, *(a.config for a in self.accounts.values())):
            for key, value in values.items():
                setattr(config, key, value)

    def play_local(self, path, loop=False, start=0):
        """A WAV for the playback device the calls use, from sample `start`.
        Returns a token; pause_local(token, False) starts it."""
        player = pj.AudioMediaPlayer()
        player.createPlayer(path, 0 if loop else pj.PJMEDIA_FILE_NO_LOOP)
        token = next(self._local_tokens)
        self.local_players[token] = player
        try:
            if start:
                player.setPos(start)
            self.setup_audio()
        except pj.Error:
            self.stop_local(token)
            raise
        return token

    def pause_local(self, token, paused):
        """Unlinked from the speaker, a player keeps its place in the file."""
        player = self.local_players.get(token)
        if player is None:
            return
        speaker = self.lib.audDevManager().getPlaybackDevMedia()
        if paused:
            player.stopTransmit(speaker)
        else:
            player.startTransmit(speaker)

    def stop_local(self, token):
        player = self.local_players.pop(token, None)
        if player is None:
            return
        with contextlib.suppress(pj.Error):
            player.stopTransmit(self.lib.audDevManager().getPlaybackDevMedia())
        destroy_native(player)
        self.setup_audio()  # back to the null device when nothing needs it

    def record_local(self, path):
        """The microphone the calls use, to a WAV. Returns a token."""
        if self.lost_device:
            raise RuntimeError("The sound card was lost: choose one with configure()")
        token = next(self._local_tokens)
        self.local_recordings[token] = None
        try:
            self.setup_audio()  # before the file: a failure leaves it alone
            recording = self.local_recordings[token] = Recording(path, "received")
            self.microphone().startTransmit(recording.received)
        except Exception:
            self.stop_local_recording(token)
            raise
        return token

    def microphone(self):
        return self.lib.audDevManager().getCaptureDevMedia()

    def microphone_level(self):
        """0 to 100, on the scale of Call.levels()."""
        return int(self.microphone().getTxLevel())

    def stop_local_recording(self, token):
        recording = self.local_recordings.pop(token, None)
        if recording is not None:
            with contextlib.suppress(pj.Error):
                self.microphone().stopTransmit(recording.received)
            destroy_native(recording.received)
            recording.close()
        self.setup_audio()

    def configure(self, changes, account_id=None):
        if set(changes) - NEXT_CALL:
            raise ValueError(
                f"Only these change without reopening: {', '.join(sorted(NEXT_CALL))}"
            )
        config = self.accounts[account_id].config if account_id else self.config
        updated = replace(config, **changes)
        if "codec" in changes:
            self.enable_codecs(updated.codec)
        if devices := {key: changes[key] for key in DEVICES & set(changes)}:
            self.use_devices(devices)
        for key in set(changes) - DEVICES:
            setattr(config, key, getattr(updated, key))

    def capabilities(self):
        tls = pj.buildHasTls()
        return {
            "pjsip_version": self.lib.libVersion().full,
            "transports": ("udp", "tcp", "tls") if tls else ("udp", "tcp"),
            "tls": tls,
            "srtp": pj.buildHasSrtp(),
            "video": pj.buildHasVideo(),
            "codecs": tuple(c.codecId for c in self.lib.codecEnum2()),
            "max_calls": pj.buildMaxCalls(),
            "max_accounts": pj.buildMaxAccounts(),
        }

    def devices(self):
        # The id is the position in this list, as setCaptureDev() takes it.
        # AudioDevInfo.id is a pjmedia_aud_dev_index, which SWIG returns as
        # an opaque pointer (and warns about a leak when it is freed).
        if not (self.audio and self.audio[0]):  # PJMEDIA refuses while one is open
            self.lib.audDevManager().refreshDevs()  # what was plugged in since
        found = self.lib.audDevManager().enumDev2()
        return [
            {
                "id": index,
                "name": d.name,
                "driver": d.driver,
                "inputs": d.inputCount,
                "outputs": d.outputCount,
            }
            for index, d in enumerate(found)
        ]

    def codecs(self):
        return [
            {"id": c.codecId, "priority": c.priority} for c in self.lib.codecEnum2()
        ]

    def handle_ip_change(self):
        self.lib.handleIpChange(pj.IpChangeParam())

    def enable_codecs(self, setting):
        """Let PJSUA use the codecs of `setting`. It has one list for every
        account; each call keeps its own in its SDP (Call.onCallSdpCreated)."""
        wanted = codec_names(setting)
        codecs = {}
        for codec in self.lib.codecEnum2():
            name = codec.codecId.split("/")[0].upper()
            codecs.setdefault(name, []).append((codec.codecId, codec.priority))
        if missing := sorted(set(wanted) - set(codecs)):
            raise ValueError(f"Codec unavailable in this build: {missing}")
        for rank, name in enumerate(wanted):
            for codec_id, priority in codecs[name]:
                if not priority:
                    self.lib.codecSetPriority(codec_id, 255 - rank)

    def validate_account(self, opt):
        if not opt.user:
            raise ValueError("server and user are required")
        if not opt.account_id or any(c.isspace() for c in opt.account_id):
            raise ValueError("account_id must be nonempty, without spaces")
        if opt.account_id in self.accounts:
            raise ValueError(f"Account already exists: {opt.account_id}")
        if len(self.accounts) >= MAX_ACCOUNTS:
            raise ValueError(f"At most {MAX_ACCOUNTS} accounts per process")
        shared = sorted(
            key
            for key in ENDPOINT_FIELDS
            if getattr(opt, key) != getattr(self.config, key)
        )
        if shared:
            raise ValueError(
                f"{', '.join(shared)}: shared by all accounts, set on the phone"
            )
        for account in self.accounts.values():
            if opt.local_port and account.config.local_port == opt.local_port:
                raise ValueError(f"local_port {opt.local_port} is already in use")
            low, high = sorted((account.config, opt), key=lambda c: c.rtp_port)
            if low.rtp_port + low.rtp_range + 2 > high.rtp_port:
                raise ValueError(
                    "Accounts need separate RTP port ranges: "
                    f"{high.rtp_port} is inside {low.rtp_port} + {low.rtp_range}"
                )

    def create_transport(self, opt):
        """The SIP transport of an account, on its local_port. Each account has its own, so an incoming
        request whose user matches no account goes to the one owning the port
        it reached (routeIncomingByTransport in packaging/pjsua2_extra.i)."""
        transport = pj.TransportConfig()
        transport.port = opt.local_port
        transport.boundAddress = opt.bind_address
        transport.publicAddress = opt.public_address
        if opt.qos:
            transport.qosType = pj.PJ_QOS_TYPE_SIGNALLING
        if opt.transport == "tls":
            files = opt.tls_ca_file or opt.tls_cert_file or opt.tls_key_file
            if files and sys.platform == "win32":  # Schannel would ignore them
                raise ValueError(
                    "tls_*_file: Windows uses its own certificate store instead"
                )
            tls = transport.tlsConfig
            # Windows checks against its own store. OpenSSL is linked in, so it
            # has no default: use the CA file of this Python's OpenSSL.
            tls.CaListFile = (
                opt.tls_ca_file or ssl.get_default_verify_paths().cafile or ""
            )
            tls.certFile, tls.privKeyFile = opt.tls_cert_file, opt.tls_key_file
            tls.verifyServer = opt.tls_verify
            tls.proto = pj.PJ_SSL_SOCK_PROTO_TLS1_2 | pj.PJ_SSL_SOCK_PROTO_TLS1_3
        kind = getattr(pj, f"PJSIP_TRANSPORT_{opt.transport.upper()}")
        return self.lib.transportCreate(kind, transport)

    def account_config(self, opt, password, transport_id):
        config = pj.AccountConfig()
        config.idUri = f"sip:{opt.user}@{opt.domain}"
        if opt.display_name:
            name = opt.display_name.replace("\\", "\\\\").replace('"', '\\"')
            config.idUri = f'"{name}" <{config.idUri}>'
        config.regConfig.registrarUri = (
            f"sip:{opt.server}:{opt.port};transport={opt.transport}"
        )
        config.regConfig.registerOnAdd = opt.register and opt.auto_register
        config.regConfig.disableRegOnModify = not (opt.register and opt.auto_register)
        config.regConfig.timeoutSec = opt.register_expires
        config.regConfig.retryIntervalSec = opt.register_retry
        add_headers(config.regConfig.headers, opt.register_headers)
        config.natConfig.udpKaIntervalSec = opt.keepalive
        config.natConfig.contactRewriteUse = int(opt.contact_rewrite)
        config.natConfig.viaRewriteUse = int(opt.via_rewrite)
        config.natConfig.sdpNatRewriteUse = int(opt.sdp_nat_rewrite)
        config.sipConfig.transportId = transport_id
        if password is not None:
            config.sipConfig.authCreds.append(
                pj.AuthCredInfo("digest", "*", opt.auth_user or opt.user, 0, password)
            )
        config.sipConfig.proxies.append(opt.route)
        if not opt.proxy:  # registrarUri says it already
            config.regConfig.proxyUse = 0
        config.mediaConfig.transportConfig.port = opt.rtp_port
        config.mediaConfig.transportConfig.portRange = opt.rtp_range
        config.mediaConfig.transportConfig.publicAddress = opt.public_address
        if opt.qos:
            config.mediaConfig.transportConfig.qosType = pj.PJ_QOS_TYPE_VOICE
        config.mediaConfig.rtcpMuxEnabled = opt.rtcp_mux
        config.mediaConfig.rtcpXrEnabled = opt.rtcp_xr
        config.natConfig.iceEnabled = opt.ice
        config.natConfig.turnEnabled = bool(opt.turn_server)
        config.natConfig.turnServer = opt.turn_server
        config.natConfig.turnUserName = opt.turn_user
        config.natConfig.turnPassword = opt.turn_password
        config.mediaConfig.srtpUse = getattr(pj, f"PJMEDIA_SRTP_{opt.srtp.upper()}")
        config.callConfig.prackUse = PRACK.index(opt.prack)
        config.callConfig.timerUse = SESSION_TIMER.index(opt.session_timer)
        if opt.session_expires:
            config.callConfig.timerSessExpiresSec = opt.session_expires
            config.callConfig.timerMinSESec = 90
        config.callConfig.holdType = getattr(
            pj, f"PJSUA_CALL_HOLD_TYPE_{opt.hold_type.upper()}"
        )
        config.mwiConfig.enabled = opt.mwi
        config.presConfig.publishEnabled = opt.publish
        # Keep the stack's secure-signaling policy for SDES keys.
        return config

    def open_account(self, password=None, config=None):
        opt = config or self.config
        self.validate_account(opt)
        self.enable_codecs(opt.codec)
        first = not self.accounts and self.transport_id is not None
        transport_id = self.transport_id if first else self.create_transport(opt)
        native = self.account_config(opt, password, transport_id)
        account = Account(self, opt, password)
        account.transport_id = transport_id
        self.accounts[opt.account_id] = account
        try:
            account.create(native)
        except pj.Error:
            account.shutdown()
            del self.accounts[opt.account_id]
            if not first:
                self.lib.transportClose(transport_id)
            raise
        return opt.account_id

    def close_account(self, account_id, wait=5):
        """Remove one account: end its calls, unregister, free its SIP port.
        The other accounts and their calls go on."""
        account = self.accounts.get(account_id)
        if account is None:
            return
        if account.transport_id == self.transport_id:
            raise ValueError("The first account closes with the phone")
        calls = [c for c in self.calls.values() if c.account_id == account_id]
        for call in calls:
            if not call.ended_at and call.getId() >= 0:
                try:
                    call.end()
                except pj.Error as error:
                    self.warn(error.info())
        deadline = time.monotonic() + wait
        while any(not c.ended_at for c in calls) and time.monotonic() < deadline:
            self.poll()
        self.reap()
        call = calls = None  # no local keeps a native call past gc.collect()
        try:
            account.drop_buddies()
            self._withdraw(account)
            account.shutdown()
        except pj.Error as error:
            self.warn(error.info())
        del self.accounts[account_id]
        port, transport_id = account.config.local_port, account.transport_id
        account = None
        gc.collect()
        self.lib.transportClose(transport_id)
        self.closed_ports.add(port)

    def _withdraw(self, account):
        """Take the registration and the presence of an account off the server."""
        if account.registered:
            try:
                account.setRegistration(False)
                self.poll(0.1)
            except pj.Error as error:  # a REGISTER still without an answer
                self.warn(error.info())
        pj.unpublish(account.getId())  # if unregistering did not
        deadline = time.monotonic() + UNPUBLISH_WAIT
        while pj.publishSession(account.getId()) and time.monotonic() < deadline:
            self.poll()  # it may have to answer a 401
        pj.endPublish(account.getId())

    def account_for(self, account_id=None):
        account = self.account if account_id is None else self.accounts.get(account_id)
        if account is None:
            raise RuntimeError("No SIP account here: use one from phone.account()")
        return account

    def set_registration(self, active, account_id=None):
        account = self.account_for(account_id)
        account.register(active)

    def start_call(self, target, headers=(), account_id=None, ref=None, codec=None):
        """Dial; the call takes `ref` (or a new one) and `codec` (or its
        account's). Returns the URI dialed."""
        self.reap()
        if len(self.calls) >= self.config.max_calls:
            raise RuntimeError("Call limit reached")
        account = self.account_for(account_id)
        destination = self.verified_uri(account.config.uri(target))
        if codec is not None:
            self.enable_codecs(codec)
        self.setup_audio(account.config)
        call = Call(account, self, ref=ref)
        if codec is not None:
            call.config = replace(call.config, codec=codec)
        params = call.media_op()
        add_headers(params.txOption.headers, headers)
        self.calls[call.ref] = call
        self.dialing = call.ref
        call.destination = destination
        try:
            with self.routed(account, destination):
                call.makeCall(destination, params)
        except pj.Error:
            self.calls.pop(call.ref, None)  # its DISCONNECTED may have done it
            raise
        finally:
            self.dialing = None
        return destination

    def end_call(self, ref):
        """Hang up the call `ref` if it is still there (a cancelled dial)."""
        call = self.calls.get(ref)
        if call is not None and not call.ended_at:
            call.end()

    def set_route(self, account_id, uri):
        """In a callback, before a request to `uri`: through the account's route,
        or straight. poll() brings the route back."""
        account = self.account_for(account_id)
        by_route = account.config.by_route(uri)
        pj.useRoute(account.getId(), by_route)
        if not by_route:
            self.off_route.append(account)

    @contextlib.contextmanager
    def routed(self, account, uri):
        """The same around a request, with the route back at once: the next
        one, or an account that gets this place in PJSUA, finds its own."""
        self.set_route(account.account_id, uri)
        try:
            yield
        finally:
            self.restore_routes()

    def restore_routes(self):
        for account in self.off_route:
            pj.useRoute(account.getId(), True)
        self.off_route.clear()

    def verified_uri(self, uri):
        if self.lib.utilVerifySipUri(uri) != 0:
            raise ValueError(f"Not a valid SIP URI: {uri}")
        return uri

    def send_request(
        self,
        method,
        target,
        headers=(),
        body="",
        content_type="",
        account_id=None,
        request_id=0,
    ):
        """Out-of-dialog request (OPTIONS, MESSAGE, NOTIFY...). The final
        response arrives as a Response event with this request_id."""
        account = self.account_for(account_id)
        params = pj.SendRequestParam()
        pj.setRequestToken(params, request_id)
        params.method = method.upper()
        params.txOption.targetUri = self.verified_uri(account.config.uri(target))
        add_headers(params.txOption.headers, headers)
        if body:
            params.txOption.contentType = content_type or "text/plain"
            params.txOption.msgBody = body
        with self.routed(account, params.txOption.targetUri):
            account.sendRequest(params)

    def subscribe(self, target, dialog=False, account_id=None):
        """Presence (and, with dialog, BLF) of `target`. Returns its URI."""
        account = self.account_for(account_id)
        uri = self.verified_uri(account.config.uri(target))
        with self.routed(account, uri):
            account.subscribe(uri, dialog)
        return uri

    def unsubscribe(self, target, account_id=None):
        account = self.account_for(account_id)
        account.unsubscribe(account.config.uri(target))

    def set_presence(self, online=True, note="", activity=None, account_id=None):
        self.account_for(account_id).set_presence(online, note, activity)

    def send_typing(self, target, typing=True, account_id=None):
        account = self.account_for(account_id)
        uri = self.verified_uri(account.config.uri(target))
        with self.routed(account, uri):
            account.send_typing(uri, typing)

    def detect_nat(self):
        """Classify the NAT via STUN (stun_servers); the result is a Nat event."""
        if not self.config.stun_servers:
            raise RuntimeError("NAT detection needs stun_servers")
        self.lib.natDetectType()

    def child_call(self, parent, incoming):
        """The Call for a call that a REFER or a Replaces starts from `parent`.
        PJSUA2 needs a new object; otherwise both calls share `parent`, and
        finish() deleting it leaves the other with a dangling pointer."""
        call = Call(self.accounts[parent.account_id], self)
        self.calls[call.ref] = call
        self.emit(
            P.Transferred,
            incoming=incoming,
            origin_ref=parent.ref,
            **call.identity(),
        )
        return call

    def offer(self, call):
        self.calls[call.ref] = call  # retain even a rejected call until DISCONNECTED
        if len(self.calls) <= self.config.max_calls:
            call.pending = True
            info = call.getInfo()
            self.emit(
                P.Incoming,
                remote_uri=info.remoteUri,
                **call.identity(info.callIdString),
            )
            params = pj.CallOpParam()
            params.statusCode = 180
            call.answer(params)
        else:
            call.pending = False
            params = pj.CallOpParam()
            params.statusCode = 486
            call.hangup(params)

    def finish(self, call):
        """A call is over: report it and let go of it.

        Called from the DISCONNECTED callback, before PJSUA can give the call
        slot to a new call. Deleting the object later made ~Call clear the
        slot's user data (and hang up) for whichever call reused the slot.
        """
        if self.calls.get(call.ref) is not call:
            return
        for method in list(call.dtmf_open):
            call.end_digit(method)  # cut by the end of the call
        call.emit_rtp()
        report = call.report()
        call.release_media()
        identity = call.identity()
        del self.calls[call.ref]
        self.emit(C.Ended, report=Report.parse(report), **identity)

    def reap(self):
        """Fallback for calls that ended without a DISCONNECTED callback."""
        for call in [c for c in self.calls.values() if c.ended_at]:
            self.finish(call)
        # A REFER/Replaces child gets its ID inside the same poll() that made
        # it. Still without one afterwards, the new call never started.
        for call in [c for c in self.calls.values() if c.getId() < 0]:
            del self.calls[call.ref]
