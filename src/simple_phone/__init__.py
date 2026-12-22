"""SIP test phone built on PJSUA2.

Layers, each built only on the ones before it:

    simple_phone.core        PJSUA2 endpoint, calls, AMD (threads, sync)
    simple_phone             AsyncPhone / Phone, Call, typed events
    simple_phone.cli         the simple-phone command

    from simple_phone import AsyncPhone, Call, Settings
    from simple_phone import pjsua2 as pj   # the bundled bindings
"""

# Python 3.15+ (PEP 810) loads these on first use, so `import simple_phone`
# and `simple-phone --help` skip PJSIP and asyncio. Older Pythons ignore it.
__lazy_modules__ = [
    "simple_phone._native",
    "simple_phone.call",
    "simple_phone.events",
    "simple_phone.models",
    "simple_phone.phone",
    "simple_phone.sync",
    "simple_phone.trace",
]

from ._native import pjsua2
from .call import Call
from .core.rtp import RtpPacket
from .events import CallEvent, Event, PhoneEvent
from .models import (
    Amd,
    AuthFailed,
    CallEnded,
    CallFailed,
    Capabilities,
    CapacityError,
    DeviceError,
    Limits,
    MediaError,
    Metric,
    Native,
    PhoneError,
    PoolTimeout,
    PortInUse,
    RegistrationFailed,
    Report,
    Settings,
    Stats,
    Timeouts,
    TransportError,
    WaitTimeout,
)
from .phone import AsyncPhone
from .sync import Phone
from .trace import Trace, redact
from .version import __version__

__all__ = [
    "Amd",
    "AsyncPhone",
    "AuthFailed",
    "Call",
    "CallEnded",
    "CallEvent",
    "CallFailed",
    "Capabilities",
    "CapacityError",
    "DeviceError",
    "Event",
    "Limits",
    "MediaError",
    "Metric",
    "Native",
    "Phone",
    "PhoneError",
    "PhoneEvent",
    "PoolTimeout",
    "PortInUse",
    "RegistrationFailed",
    "Report",
    "RtpPacket",
    "Settings",
    "Stats",
    "Timeouts",
    "Trace",
    "TransportError",
    "WaitTimeout",
    "__version__",
    "pjsua2",
    "redact",
]
