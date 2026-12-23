"""Typed events, grouped like Textual messages: Call.Dtmf, Phone.Incoming...

Every event has `at` (epoch seconds), `phone` and `call` (None for account
events). The core creates them; the API fills in `phone` and `call`.
Handlers are found by type: `@phone.on(Call.Dtmf)`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .core.rtp import RtpPacket
from .core.sip import SipMessage
from .models import Amd, Report, Stats


@dataclass(kw_only=True)
class Event:
    at: float = field(default_factory=time.time)
    phone: Any = field(default=None, repr=False)
    call: Any = field(default=None, repr=False)
    # Routing, set by the core: account, call reference, SIP Call-ID.
    account_id: str | None = field(default=None, repr=False)
    ref: str | None = field(default=None, repr=False)
    call_id: str | None = field(default=None, repr=False)


class CallEvent(Event):
    """Belongs to one call."""


class PhoneEvent(Event):
    """Belongs to an account, outside any call."""


class CallEvents:
    """Events of one call. Reached as Call.<Name>."""

    @dataclass(kw_only=True)
    class StateChanged(CallEvent):
        state: str  # CALLING EARLY CONNECTING CONFIRMED DISCONNECTED INCOMING
        code: int
        reason: str
        remote_uri: str = ""

    @dataclass(kw_only=True)
    class Answered(CallEvent):
        pass

    @dataclass(kw_only=True)
    class Ended(CallEvent):
        report: Report

    @dataclass(kw_only=True)
    class Sip(CallEvent):
        message: SipMessage

    @dataclass(kw_only=True)
    class Rtp(CallEvent):  # with capture_rtp: what passed since the last one
        packets: list[RtpPacket] = field(repr=False)

    @dataclass(kw_only=True)
    class Dtmf(CallEvent):  # received: when the digit starts
        digit: str
        method: str = "rfc4733"

    @dataclass(kw_only=True)
    class DtmfEnded(CallEvent):  # received: when the digit of a Dtmf ends
        digit: str
        method: str
        duration_ms: int | None  # None: the far end did not say, or it was lost

    @dataclass(kw_only=True)
    class DtmfSent(CallEvent):  # each digit, when it starts to go out
        digit: str
        method: str
        duration_ms: int

    @dataclass(kw_only=True)
    class MediaChanged(CallEvent):
        status: str = ""  # ACTIVE LOCAL_HOLD REMOTE_HOLD ...
        held: bool = False

    @dataclass(kw_only=True)
    class Stats(CallEvent):
        stats: Stats

    @dataclass(kw_only=True)
    class Amd(CallEvent):
        amd: Amd

        @property
        def result(self):
            return self.amd.result

    @dataclass(kw_only=True)
    class Transaction(CallEvent):  # in-dialog request/response (INFO, UPDATE...)
        method: str
        code: int
        reason: str
        request_id: int = 0  # the transaction; call.request() waits for its own

    @dataclass(kw_only=True)
    class TransferStatus(CallEvent):  # progress of a transfer we sent
        code: int
        reason: str
        final: bool
        success: bool

    @dataclass(kw_only=True)
    class TransferRequest(CallEvent):  # REFER received
        target: str
        accepted: bool

    @dataclass(kw_only=True)
    class Redirected(CallEvent):  # 3xx
        target: str
        followed: bool

    @dataclass(kw_only=True)
    class Reinvite(CallEvent):
        has_offer: bool

    @dataclass(kw_only=True)
    class Text(CallEvent):  # RTT received: characters as typed (\b erases)
        text: str

    @dataclass(kw_only=True)
    class Message(CallEvent):  # in-dialog MESSAGE
        from_uri: str
        content_type: str
        body: str


class PhoneEvents:
    """Events of a phone (an account). Reached as Phone.<Name> or
    AsyncPhone.<Name>: the same types."""

    @dataclass(kw_only=True)
    class Incoming(PhoneEvent):  # `call` is the ringing call
        remote_uri: str

    @dataclass(kw_only=True)
    class Transferred(PhoneEvent):
        """A transfer started `call`: the outgoing call a REFER asked for, or
        the incoming one (already answered) that replaces `origin`."""

        incoming: bool
        origin: Any = field(default=None, repr=False)  # the call it came from
        origin_ref: str = field(default="", repr=False)

    @dataclass(kw_only=True)
    class Registration(PhoneEvent):  # every REGISTER result
        code: int
        reason: str
        active: bool
        expires: int = 0  # seconds the registrar granted; 0 when not active

    @dataclass(kw_only=True)
    class Sip(PhoneEvent):  # outside a call: REGISTER, OPTIONS, MESSAGE...
        message: SipMessage

    @dataclass(kw_only=True)
    class Response(PhoneEvent):  # final answer to phone.request()
        method: str
        code: int
        reason: str
        request_id: int = 0  # pairs it with its phone.request()

    @dataclass(kw_only=True)
    class Message(PhoneEvent):  # MESSAGE received outside a call
        from_uri: str
        content_type: str
        body: str

    @dataclass(kw_only=True)
    class Mwi(PhoneEvent):  # voicemail status (Settings.mwi)
        waiting: bool  # Messages-Waiting: yes
        body: str  # the message-summary, e.g. "Voice-Message: 2/8 (0/0)"

    @dataclass(kw_only=True)
    class Presence(PhoneEvent):  # NOTIFY for phone.subscribe(uri)
        uri: str
        online: bool | None  # None: unknown
        status: str  # "Online", "Busy"...
        note: str
        activity: str | None = None  # "away", "busy"

    @dataclass(kw_only=True)
    class PublishFailed(PhoneEvent):  # the server refuses PUBLISH: once, until it works
        code: int  # 405, 489...; 408: no answer
        reason: str

    @dataclass(kw_only=True)
    class DialogState(PhoneEvent):  # BLF: phone.subscribe(uri, dialog=True)
        uri: str  # the monitored entity
        state: str  # terminated (idle), trying, proceeding, early, confirmed
        body: str  # the dialog-info XML

    @dataclass(kw_only=True)
    class Typing(PhoneEvent):  # RFC 3994 is-composing
        from_uri: str
        typing: bool

    @dataclass(kw_only=True)
    class Rejected(PhoneEvent):  # INVITE refused by PJSUA before any Call
        code: int
        reason: str
        remote_uri: str

    @dataclass(kw_only=True)
    class Nat(PhoneEvent):  # phone.nat_type()
        type: str  # "Symmetric", "Full cone"...
        ok: bool
        reason: str

    @dataclass(kw_only=True)
    class DeviceLost(PhoneEvent):  # the sound card failed: calls go on without it
        direction: str  # capture, playback or both
        reason: str

    @dataclass(kw_only=True)
    class Log(PhoneEvent):
        level: int
        text: str

    @dataclass(kw_only=True)
    class Warning(PhoneEvent):
        text: str
