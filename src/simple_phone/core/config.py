"""Settings of an account and of the endpoint (simple_phone.Settings)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

AUTO_CODECS = ("PCMA", "PCMU")  # what codec="auto" means
MEDIA_MODES = ("silent", "echo", "wav", "mic")
RECORD_MIXES = ("received", "both", "stereo")
MAX_CALLS = 128  # PJSUA_MAX_CALLS in packaging/config_site.h
MAX_ACCOUNTS = 64  # PJSUA_MAX_ACC
MEDIA_PORTS_PER_CALL = 8  # call, stream, tap, sink, player, recorder, tones, play
DTMF_DIGITS = set("0123456789*#ABCD")
PRACK = ("off", "mandatory", "optional")  # in PJSUA_100REL_* order
SESSION_TIMER = ("off", "optional", "required", "always")  # PJSUA_SIP_TIMER_*
# Not sips: that one asks for TLS on the whole way, and goes as it is
HOST_PORT = re.compile(r"\bsip:(?:[^@>]*@)?(\[[^\]]+\]|[^:;?>]+)(?::(\d+))?", re.I)
CHOICES = {
    "transport": ("udp", "tcp", "tls"),
    "media": MEDIA_MODES,
    "record_mix": RECORD_MIXES,
    "srtp": ("disabled", "optional", "mandatory"),
    "prack": PRACK,
    "session_timer": SESSION_TIMER,
    "hold_type": ("rfc3264", "rfc2543"),
}
# What a call reads when it starts: phone.configure() changes these for the
# next call. The rest is fixed when the account or the endpoint opens.
NEXT_CALL = {
    "media", "wav", "wav_loop", "speaker", "record", "record_mix", "capture_device",
    "playback_device", "codec", "follow_redirects", "accept_transfers", "text", "amd",
    "amd_initial_silence_ms", "amd_greeting_ms", "amd_after_greeting_silence_ms",
    "amd_total_ms", "amd_voice_rms", "amd_max_words", "capture_rtp",
}  # fmt: skip
# One sound card per process: configure() changes these for every account, at
# once when the card is in use.
DEVICES = {"capture_device", "playback_device"}
RANGES = {
    "max_calls": (1, MAX_CALLS),
    "port": (1, 65535),
    "local_port": (0, 65535),
    "rtp_port": (1024, 65534),
    "rtp_range": (2, 64510),
    "amd_initial_silence_ms": (100, 60000),
    "amd_greeting_ms": (100, 60000),
    "amd_after_greeting_silence_ms": (100, 60000),
    "amd_total_ms": (500, 60000),
    "amd_voice_rms": (1, 32767),
    "amd_max_words": (1, 100),
    "register_expires": (1, 86400),
    "register_retry": (0, 86400),
    "keepalive": (0, 3600),
    "session_expires": (0, 86400),
    "ptime": (0, 120),
    "jb_init_ms": (-1, 10000),
    "jb_max_ms": (-1, 10000),
    "rx_drop_pct": (0, 100),
    "tx_drop_pct": (0, 100),
    "sip_t1_ms": (1, 60000),
    "sip_t2_ms": (1, 60000),
    "sip_t4_ms": (1, 60000),
    "sip_timeout_ms": (1, 600000),
}


@dataclass
class Config:
    # account; without server and user, a phone that only opens PJSIP
    server: str = ""
    user: str = ""
    port: int = 5060
    auth_user: str | None = None
    domain: str | None = None
    proxy: str | None = None
    register: bool = True
    auto_register: bool = True
    account_id: str = "default"
    display_name: str = ""  # "Name" <sip:...> in From and Contact
    register_expires: int = 300  # Expires asked in REGISTER, s
    register_retry: int = 300  # wait after a failed REGISTER, s; 0: no retry
    register_headers: tuple[str, ...] = ()  # "Name: value", on REGISTER only
    # media
    media: str = "silent"
    wav: str = "reference.wav"
    wav_loop: bool = False
    speaker: bool = False  # play received audio on the sound card
    record: str | None = None
    record_mix: str = "received"  # or both (mixed), stereo (left rx, right tx)
    codec: str = "auto"
    capture_device: int | None = None
    playback_device: int | None = None
    ec_tail: int = 200
    amd: bool = True  # classify outgoing calls: human, IVR, announcement
    # AMD limits (Asterisk's defaults); voice counts from the first voice
    amd_initial_silence_ms: int = 2500  # nobody spoke this long: "silence"
    amd_greeting_ms: int = 2000  # speech longer than this: "machine" (Asterisk: 1500)
    amd_after_greeting_silence_ms: int = 800  # quiet after a short hello: "human"
    amd_total_ms: int = 5000  # no decision by then: "unsure"
    amd_voice_rms: int = 400  # frames below this level are silence
    amd_max_words: int = 6  # this many words in a row: "machine" (Asterisk: 3)
    follow_redirects: bool = False  # 3xx: follow the new target, as httpx does
    accept_transfers: bool = True  # REFER received: accept (202) or decline (603)
    prack: str = "off"  # 100rel (RFC 3262): off, optional, mandatory
    session_timer: str = "off"  # RFC 4028: off, optional, required, always
    session_expires: int = 0  # Session-Expires, s (at least 90); 0: PJSUA's 1800
    hold_type: str = "rfc3264"  # hold as a=sendonly (rfc3264) or c=0.0.0.0 (rfc2543)
    text: bool = False  # RTT (RFC 4103): offer a T.140 text stream
    mwi: bool = False  # SUBSCRIBE to message-summary: voicemail as Phone.Mwi
    publish: bool = False  # PUBLISH (RFC 3903) what set_presence() says
    # network and timing
    local_port: int = 5070
    rtp_port: int = 40000
    rtp_range: int = 100  # ports from rtp_port on: a call takes two (RTP, RTCP)
    log_level: int = 3
    stats_interval: float = 1
    transport: str = "udp"
    bind_address: str = ""
    public_address: str = ""
    stun_servers: tuple[str, ...] = ()
    ice: bool = False
    turn_server: str = ""
    turn_user: str = ""
    turn_password: str = ""
    tls_ca_file: str = ""
    tls_verify: bool = True
    tls_cert_file: str = ""  # PEM certificate we present (mutual TLS, incoming)
    tls_key_file: str = ""  # its private key
    srtp: str = "disabled"
    keepalive: int = 15  # UDP keep-alive to the registrar, s; 0: off
    contact_rewrite: bool = True  # Contact from the address the registrar saw
    via_rewrite: bool = True  # Via from that address
    sdp_nat_rewrite: bool = False  # SDP c= from that address too
    qos: bool = False  # DSCP: SIP as signalling (CS3), RTP as voice (EF)
    rtcp_mux: bool = False  # RTP and RTCP on one port (RFC 5761)
    rtcp_xr: bool = False  # send RTCP-XR VoIP metrics (RFC 3611); reported in streams
    capture_rtp: bool = False  # keep a copy of each RTP and RTCP packet of a call
    max_calls: int = 1
    compact_headers: bool = False  # send i:, f:, v:... (RFC 3261 compact form)
    user_agent: str = ""  # User-Agent header on every request; empty: none
    # media tuning, process-wide
    ptime: int = 0  # ms of audio per RTP packet; 0: the codec's (20)
    vad: bool = False  # silence suppression: no RTP while quiet
    jb_init_ms: int = -1  # jitter buffer initial delay; -1: PJSUA's
    jb_max_ms: int = -1  # jitter buffer maximum; -1: PJSUA's
    rx_drop_pct: int = 0  # drop this % of received RTP (simulated loss)
    tx_drop_pct: int = 0  # drop this % of sent RTP
    # SIP transaction timers (RFC 3261), process-wide
    sip_t1_ms: int = 500
    sip_t2_ms: int = 4000
    sip_t4_ms: int = 5000
    sip_timeout_ms: int = 32000  # a request without a final answer fails (408)

    def __post_init__(self):
        self.domain = self.domain or self.server
        if bool(self.server) != bool(self.user):
            raise ValueError("server and user are required")
        for name, allowed in CHOICES.items():
            if getattr(self, name) not in allowed:
                raise ValueError(f"{name} must be one of {', '.join(allowed)}")
        for name, (low, high) in RANGES.items():
            if not low <= getattr(self, name) <= high:
                raise ValueError(f"{name} must be between {low} and {high}")
        if self.rtp_port % 2:
            raise ValueError("rtp_port must be even")
        if self.rtp_port + self.rtp_range > 65535:
            raise ValueError("rtp_port + rtp_range must fit below 65536")
        if 0 < self.session_expires < 90:
            raise ValueError("session_expires must be 0 or at least 90 (RFC 4028)")
        if any(c in self.display_name + self.user_agent for c in "\r\n"):
            raise ValueError("display_name and user_agent must be one line")
        if self.turn_server and not self.ice:
            raise ValueError("TURN requires ICE")
        if not math.isfinite(self.stats_interval) or self.stats_interval <= 0:
            raise ValueError("stats_interval must be positive and finite")

    def uri(self, target) -> str:
        """'1002' becomes sip:1002@domain, '1002@host' sip:1002@host; a
        sip: URI is kept as is."""
        if target.startswith(("sip:", "sips:")):
            return target
        if "@" in target:
            return f"sip:{target}"
        return f"sip:{target}@{self.domain}"

    @property
    def route(self) -> str:
        """Where the requests of the account go: `proxy`, or its server. `hide`
        is PJSIP's: it follows the route and writes no Route header."""
        if self.proxy:
            return self.proxy
        kind = "" if self.transport == "udp" else f";transport={self.transport}"
        return f"<sip:{self.server}:{self.port}{kind};lr;hide>"

    def by_route(self, uri) -> bool:
        """Whether a request to `uri` takes the route. Without a proxy, a URI
        with another host or port goes straight there."""
        if self.proxy:
            return True
        found = HOST_PORT.search(uri)
        if found is None:
            return False
        host, port = found[1].lower(), int(found[2] or self.port)
        hosts = (self.server.lower(), (self.domain or self.server).lower())
        return host in hosts and port == self.port
