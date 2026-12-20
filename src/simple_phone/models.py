"""Settings, limits, errors and the result types of the public API."""

from __future__ import annotations

import errno
import json
from dataclasses import asdict, dataclass

from .core.config import MAX_CALLS
from .core.config import Config as Settings

__all__ = [
    "Amd",
    "AuthFailed",
    "CallEnded",
    "CallFailed",
    "Capabilities",
    "CapacityError",
    "DeviceError",
    "Limits",
    "MediaError",
    "Native",
    "PhoneError",
    "PoolTimeout",
    "PortInUse",
    "RegistrationFailed",
    "Report",
    "Settings",
    "Stats",
    "Timeouts",
    "TransportError",
    "WaitTimeout",
]


# -- configuration --


@dataclass(frozen=True)
class Limits:
    """Like httpx.Limits, for the calls a phone dials. `max_calls`: dialed
    calls at once (SIPp -l; the endpoint holds up to 128 calls in total);
    dial() waits for a slot. `calls_per_second`: new calls per second
    (SIPp -r); None = unlimited. Incoming calls beyond 128 get 486."""

    max_calls: int = 4
    calls_per_second: float | None = None

    def __post_init__(self):
        if not 1 <= self.max_calls <= MAX_CALLS:
            raise ValueError(f"max_calls must be between 1 and {MAX_CALLS}")
        if self.calls_per_second is not None and self.calls_per_second <= 0:
            raise ValueError("calls_per_second must be positive")


@dataclass(frozen=True)
class Timeouts:
    """Default waits, in seconds. `pool`: for a free call slot (Limits)."""

    register: float = 30
    setup: float = 30  # until answered
    pool: float = 30
    request: float = 10  # out-of-dialog and in-dialog requests


# -- errors --


@dataclass(frozen=True)
class Native:
    """The PJSIP error behind a PhoneError."""

    status: int  # pj_status_t, e.g. 171060 (PJSIP_EUNSUPTRANSPORT)
    title: str  # the PJSIP call that failed
    reason: str  # PJSIP's own text


class PhoneError(Exception):
    """Every error of the library. `kind` is a stable name for the family
    (compare it, or catch the subclass); `native` is the PJSIP error behind
    it, or None. Wrong settings raise ValueError instead."""

    kind = "error"

    def __init__(self, message="", native: Native | None = None):
        super().__init__(message)
        self.native = native


class TransportError(PhoneError):
    """A SIP transport: unsupported in this build (TLS), TLS handshake,
    name resolution, network."""

    kind = "transport"


class PortInUse(TransportError):
    """Another program (or account) already has the SIP or RTP port."""

    kind = "port"


class CapacityError(PhoneError):
    """A limit of this process: too many calls, accounts or media ports."""

    kind = "capacity"


class MediaError(PhoneError):
    """Codecs, WAV files, the conference bridge, streams."""

    kind = "media"


class DeviceError(MediaError):
    """A sound card: no such device, it cannot open, it went away."""

    kind = "device"


class CallEnded(PhoneError):
    """The call is over: nothing more can be done on it."""

    kind = "ended"


class RegistrationFailed(PhoneError):
    kind = "registration"

    def __init__(self, code, reason):
        super().__init__(f"REGISTER rejected: {code} {reason}")
        self.code, self.reason = code, reason


class AuthFailed(RegistrationFailed):
    """REGISTER refused for its credentials (401, 403 or 407)."""

    kind = "auth"


def registration_failed(code, reason) -> RegistrationFailed:
    kind = AuthFailed if code in (401, 403, 407) else RegistrationFailed
    return kind(code, reason)


# PJSIP status codes come in blocks of 50000 (pj/errno.h and each library's).
_OS_ERRORS = 120000  # PJ_ERRNO_START_SYS: 120000 + the OS's errno
_FAMILIES = (
    ((70003, 70003), CapacityError),  # PJ_ETOOMANYCONN
    ((70010, 70011), CapacityError),  # PJ_ETOOMANY, PJ_EBUSY
    ((70018, 70018), TransportError),  # PJ_ERESOLVE
    ((171060, 171065), TransportError),  # PJSIP_EUNSUPTRANSPORT ... ETPNOTAVAIL
    ((171160, 171173), TransportError),  # PJSIP_TLS_*
    ((220000, 269999), MediaError),  # PJMEDIA
    ((370000, 419999), TransportError),  # PJNATH: STUN, TURN, ICE
    ((420000, 469999), DeviceError),  # PJMEDIA audio devices
)


def phone_error(exc) -> PhoneError:
    """The PhoneError for an error that came from the engine thread."""
    status = getattr(exc, "status", None)
    if status is None:
        return PhoneError(str(exc))
    native = Native(status, exc.title, exc.reason)
    kind = PhoneError
    if status == _OS_ERRORS + errno.EADDRINUSE:
        kind = PortInUse
    else:
        for (low, high), family in _FAMILIES:
            if low <= status <= high:
                kind = family
    return kind(str(exc), native)


class CallFailed(PhoneError):
    """The call ended before what you were waiting for."""

    kind = "call"

    def __init__(self, code, reason, waiting_for):
        super().__init__(f"{code} {reason} (waiting for {waiting_for})")
        self.code, self.reason, self.waiting_for = code, reason, waiting_for


class WaitTimeout(PhoneError, TimeoutError):
    kind = "timeout"

    def __init__(self, waiting_for, timeout, state=None):
        where = f" (state {state})" if state else ""
        super().__init__(f"{waiting_for}: nothing within {timeout:g}s{where}")
        self.waiting_for, self.timeout, self.state = waiting_for, timeout, state


class PoolTimeout(WaitTimeout):
    """No free call slot (Limits.max_calls) within Timeouts.pool."""

    kind = "capacity"


# -- results: plain views over the core dicts (`raw` keeps everything) --


@dataclass(frozen=True)
class Capabilities:
    """What this install can do (phone.capabilities()): it differs by
    platform and by how PJSIP was built."""

    version: str  # simple-phone
    pjsip_version: str
    platform: str  # sys.platform: linux, win32, darwin
    transports: tuple[str, ...]  # of Settings.transport: udp, tcp and maybe tls
    tls: bool
    srtp: bool
    video: bool
    codecs: tuple[str, ...]  # e.g. "PCMA/8000/1", in priority order
    max_calls: int  # per process
    max_accounts: int


@dataclass
class Amd:
    result: str  # human, machine, voicemail, sit, silence, unsure
    reason: str
    hints: dict | None  # SIP layer: answer_seconds, ringing, fast_answer, ...
    raw: dict
    leading_silence_ms: int | None = None  # quiet before the first voice

    @classmethod
    def parse(cls, data) -> Amd:
        return cls(
            data["result"],
            data["reason"],
            data.get("hints"),
            dict(data),
            leading_silence_ms=data.get("leading_silence_ms"),
        )


@dataclass(frozen=True)
class Metric:
    """One RTP measure, and who made it."""

    value: float | None  # None: no sample
    unit: str
    source: str  # "local": measured here; "remote": from the far end's RTCP


@dataclass
class Stats:
    codec: str
    remote_rtp: str
    mos: float | None
    rx_packets: int
    tx_packets: int
    rx_lost: int
    rx_loss_percent: float
    jitter_ms: float | None  # RX mean
    rtt_ms: float | None  # mean
    jitter_buffer_ms: int | None  # average delay in the jitter buffer
    raw: dict

    @property
    def metrics(self) -> dict[str, Metric]:
        """Every measure with its unit and who made it. Loss and jitter of
        what we sent are the far end's word (RTCP): None without it."""
        rx, tx = self.raw["rx"], self.raw["tx"]
        heard = rx["packets"] > 0  # something arrived to be measured
        told = tx["rtcp_updates"] > 0  # the far end reported at least once
        tx_jitter = (tx.get("jitter_ms") or {}).get("mean")
        tx_lost = tx["lost_packets"] if told else None
        tx_loss = _share(tx_lost, tx["packets"] - tx_lost) if told else None
        rx_loss = _share(rx["lost_packets"], rx["packets"])
        buffer = self.jitter_buffer_ms if heard else None
        return {
            "mos": Metric(self.mos, "MOS", "local"),  # estimated, E-model
            "rtt_ms": Metric(self.rtt_ms, "ms", "local"),
            "rx_packets": Metric(rx["packets"], "packets", "local"),
            "rx_lost": Metric(
                rx["lost_packets"] if heard else None, "packets", "local"
            ),
            "rx_loss_percent": Metric(rx_loss, "%", "local"),
            "rx_jitter_ms": Metric(self.jitter_ms, "ms", "local"),
            "jitter_buffer_ms": Metric(buffer, "ms", "local"),
            "tx_packets": Metric(tx["packets"], "packets", "local"),
            "tx_lost": Metric(tx_lost, "packets", "remote"),
            "tx_loss_percent": Metric(tx_loss, "%", "remote"),
            "tx_jitter_ms": Metric(tx_jitter if told else None, "ms", "remote"),
        }

    @classmethod
    def parse(cls, streams) -> Stats | None:
        if not streams:
            return None
        s = max(streams, key=lambda s: (s["generation"], s["media_index"]))
        rx = s["rx"]
        received, lost = rx["packets"], rx["lost_packets"]
        return cls(
            codec=s["codec"],
            remote_rtp=s["remote_rtp"],
            mos=s.get("mos_estimated"),
            rx_packets=received,
            tx_packets=s["tx"]["packets"],
            rx_lost=lost,
            rx_loss_percent=100 * lost / (received + lost) if received + lost else 0.0,
            jitter_ms=(rx.get("jitter_ms") or {}).get("mean"),
            rtt_ms=(s.get("rtt_ms") or {}).get("mean"),
            jitter_buffer_ms=(s.get("jitter_buffer") or {}).get("avg_delay_ms"),
            raw=s,
        )


def _share(lost, received):
    total = lost + received
    return round(100 * lost / total, 2) if total else None


@dataclass
class Report:
    answered: bool
    code: int | None
    reason: str | None
    connected_seconds: float
    answer_time_seconds: float | None
    amd: Amd | None
    stats: Stats | None
    raw: dict
    pdd_seconds: float | None = None  # INVITE to ringing; None for incoming
    ended_by: str | None = None  # local, remote or network
    # hangup, cancelled (before the answer), rejected, timeout, transport
    end_reason: str | None = None
    end_cause: str | None = None  # the far end's Reason header, as received

    def to_dict(self) -> dict:
        """The report as plain values: the fields, `metrics` and `raw`."""
        fields = {k: v for k, v in vars(self).items() if k not in ("stats", "raw")}
        metrics = self.stats.metrics if self.stats else {}
        return {
            **fields,
            "amd": self.amd.raw if self.amd else None,
            "codec": self.stats.codec if self.stats else None,
            "metrics": {name: asdict(metric) for name, metric in metrics.items()},
            "raw": self.raw,
        }

    def to_json(self, indent=2) -> str:
        return json.dumps(self.to_dict(), indent=indent, default=str)

    @property
    def mos(self) -> float | None:
        return self.stats.mos if self.stats else None

    @classmethod
    def parse(cls, report) -> Report:
        return cls(
            answered=report.get("answered", False),
            code=report.get("last_sip_code"),
            reason=report.get("last_sip_reason"),
            connected_seconds=report.get("connected_seconds", 0),
            answer_time_seconds=report.get("answer_time_seconds"),
            amd=Amd.parse(report["amd"]) if report.get("amd") else None,
            stats=Stats.parse(report.get("streams")),
            raw=report,
            pdd_seconds=report.get("pdd_seconds"),
            ended_by=report.get("ended_by"),
            end_reason=report.get("end_reason"),
            end_cause=report.get("end_cause"),
        )
