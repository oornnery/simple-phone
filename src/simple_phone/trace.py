"""The SIP messages of a call: their flow, a ladder, and evidence to hand
over (text or a capture), with passwords and keys removed."""

from __future__ import annotations

import ipaddress
import re
import struct
from operator import itemgetter
from pathlib import Path

REMOVED = "<removed>"
PCAP_NOTE = (
    "Rebuilt by simple-phone from the PJSIP log, not captured on the wire: "
    "addresses and times are the log's, every message is written as UDP, "
    "and passwords and keys may have been removed. RTP and RTCP, if any, are "
    "copies PJSIP's media transport made of each packet, SRTP decrypted."
)
_SECRETS = (
    # Digest: the answer to the challenge, and what it was computed with
    (re.compile(r'(?i)\b(response|cnonce)="[^"]*"'), rf'\1="{REMOVED}"'),
    (re.compile(r"(?im)^((?:proxy-)?authorization\s*:\s*(?:basic|bearer))\s.*$"),
     rf"\1 {REMOVED}"),
    (re.compile(r"(?i)(sips?:[^:@\s;<>]+):[^@\s;<>]+@"), rf"\1:{REMOVED}@"),
    (re.compile(r"(?im)^(a=crypto:.*?inline:)\S+"), rf"\1{REMOVED}"),  # SRTP key
    (re.compile(r"(?im)^(a=ice-pwd:)\S+"), rf"\1{REMOVED}"),
)  # fmt: skip
_LENGTH = re.compile(r"(?im)^(content-length|l)(\s*:\s*)\d+")


def redact(raw: str) -> str:
    """A SIP message without its secrets: Digest response and cnonce, Basic
    and Bearer credentials, passwords in URIs, SRTP keys and the ICE
    password. Content-Length follows the body."""
    clean = raw
    for pattern, replacement in _SECRETS:
        clean = pattern.sub(replacement, clean)
    head, separator, body = clean.partition("\r\n\r\n")
    if clean != raw and separator and body:
        head = _LENGTH.sub(rf"\g<1>\g<2>{len(body.encode())}", head)
    return head + separator + body


class Trace(list):
    """The SIP messages of a call, in order."""

    def flow(self) -> list[str]:
        """['INVITE', '100', '180', '200', 'ACK', 'BYE', '200']"""
        return [m.method if m.is_request else str(m.code) for m in self]

    def ladder(self) -> str:
        """One line a message: seconds since the first, direction, what it
        is and the other side.

            0.000  -->  INVITE (SDP)          UDP 10.0.0.1:5060
            0.021  <--  100 Trying · INVITE   UDP 10.0.0.1:5060
        """
        start = self[0].at if self else 0.0
        width = max((len(m.label) for m in self), default=0)
        return "\n".join(
            f"{m.at - start:8.3f}  {'-->' if m.direction == 'TX' else '<--'}  "
            f"{m.label:<{width}}  {m.transport} {m.peer}"
            + ("  (cut short in the log)" if m.truncated else "")
            for m in self
        )

    def text(self, redact_secrets: bool = True) -> str:
        """The ladder, then every message in full."""
        parts = [self.ladder(), ""]
        for index, message in enumerate(self):
            raw = redact(message.raw) if redact_secrets else message.raw
            arrow = "sent to" if message.direction == "TX" else "received from"
            parts.append(f"--- {index + 1}: {arrow} {message.transport} {message.peer}")
            parts.append(raw.replace("\r\n", "\n").rstrip("\n"))
            parts.append("")
        return "\n".join(parts)

    def save(self, path, redact_secrets: bool = True, rtp=()) -> Path:
        """Write the trace to `path`: a .pcapng capture for Wireshark, rebuilt
        from the log and marked so, or text() for any other suffix. Secrets
        are removed unless redact_secrets=False. rtp: packets to put in the
        capture too (call.rtp)."""
        path = Path(path)
        if path.suffix.lower() == ".pcapng":
            path.write_bytes(_pcapng(self, redact_secrets, rtp))
        elif rtp:
            raise ValueError("RTP packets need a .pcapng file")
        else:
            path.write_text(self.text(redact_secrets), encoding="utf-8")
        return path


# -- a capture rebuilt from the log (pcapng, raw IP packets) --


def _address(text):
    """'10.0.0.1:5060' or '[::1]:5060' as (ip_address, port), else None."""
    host, _, port = text.strip().rpartition(":")
    try:
        return ipaddress.ip_address(host.strip("[]")), int(port)
    except ValueError:
        return None


def _local(trace):
    """Our address: the top Via of a request we sent, or of a response we
    received. The log names only the other side."""
    for message in trace:
        if (message.direction == "TX") == message.is_request:
            sent_by = message.headers.get("via", "").partition(";")[0].split()[-1:]
            if sent_by and (found := _address(sent_by[0])):
                return found
    return None


def _checksum(data):
    data += b"\0" * (len(data) % 2)
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def _packet(source, target, payload):
    """An IP packet carrying `payload` as UDP from `source` to `target`."""
    (src, sport), (dst, dport) = source, target
    length = 8 + len(payload)
    udp = struct.pack("!HHHH", sport, dport, length, 0) + payload
    if src.version == 6:
        pseudo = src.packed + dst.packed + struct.pack("!IHBB", length, 0, 0, 17)
        ip = struct.pack("!IHBB", 6 << 28, length, 17, 64) + src.packed + dst.packed
    else:
        pseudo = src.packed + dst.packed + struct.pack("!BBH", 0, 17, length)
        ip = struct.pack("!BBHHHBBH", 0x45, 0, 20 + length, 0, 0, 64, 17, 0)
        ip += src.packed + dst.packed
        ip = ip[:10] + struct.pack("!H", _checksum(ip)) + ip[12:]
    check = _checksum(pseudo + udp) or 0xFFFF
    return ip + udp[:6] + struct.pack("!H", check) + udp[8:]


def _block(kind, body):
    body += b"\0" * (-len(body) % 4)
    size = struct.pack("<I", 12 + len(body))
    return struct.pack("<I", kind) + size + body + size


def _option(code, value):
    return struct.pack("<HH", code, len(value)) + value + b"\0" * (-len(value) % 4)


def _sip_datagrams(trace, redact_secrets):
    """(epoch seconds, source, target, payload) of each message."""
    local = _local(trace)
    for message in trace:
        peer = _address(message.peer)
        if peer is None:
            continue  # a peer the log did not name as address:port
        ours = local if local and local[0].version == peer[0].version else None
        ours = ours or (type(peer[0])(0), 5060)  # unknown: the unspecified address
        raw = redact(message.raw) if redact_secrets else message.raw
        ends = (ours, peer) if message.direction == "TX" else (peer, ours)
        yield message.at, *ends, raw.encode()


def _rtp_datagrams(packets):
    for packet in packets:
        source, target = _address(packet.source), _address(packet.target)
        if source and target:
            yield packet.at, source, target, packet.data


def _pcapng(trace, redact_secrets, rtp):
    end = struct.pack("<HH", 0, 0)
    comment, app = _option(1, PCAP_NOTE.encode()), _option(4, b"simple-phone")
    header = struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1) + comment + app + end
    blocks = [_block(0x0A0D0D0A, header)]
    blocks.append(_block(1, struct.pack("<HHI", 101, 0, 0)))  # LINKTYPE_RAW
    datagrams = [*_sip_datagrams(trace, redact_secrets), *_rtp_datagrams(rtp)]
    for at, source, target, payload in sorted(datagrams, key=itemgetter(0)):
        data = _packet(source, target, payload)
        micros = int(at * 1_000_000)
        body = struct.pack(
            "<IIIII", 0, micros >> 32, micros & 0xFFFFFFFF, len(data), len(data)
        )
        blocks.append(_block(6, body + data + b"\0" * (-len(data) % 4)))
    return b"".join(blocks)
