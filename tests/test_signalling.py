"""SIP over UDP that a PBX on the same machine never shows: lost, repeated and
late messages. The far end is a bare socket that sends exactly what we tell it."""

import asyncio
import socket
import unittest

from test_api import local, until

from simple_phone import AsyncPhone, Call, CallFailed, Limits

ECHOED = ("via", "from", "to", "call-id", "cseq")


def method(lines):
    return lines[0].split(" ")[0]


def header(lines, name):
    return next(x for x in lines if x.lower().startswith(f"{name}:"))


class Peer:
    """A SIP user agent written by hand: nothing happens that the test does
    not ask for, not even a retransmission."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.uri = f"sip:peer@127.0.0.1:{self.port}"
        self.contact = f"Contact: <{self.uri}>"
        self.sdp = "\r\n".join(
            [
                "v=0",
                "o=- 1 1 IN IP4 127.0.0.1",
                "s=-",
                "c=IN IP4 127.0.0.1",
                "t=0 0",
                "m=audio 45998 RTP/AVP 8",
                "a=rtpmap:8 PCMA/8000",
                "",
            ]
        )

    async def receive(self, wanted):
        """The next message that starts with `wanted`, and who sent it."""
        while True:
            data, address = await asyncio.to_thread(self.sock.recvfrom, 65535)
            lines = data.decode().split("\r\n")
            if lines[0].startswith(wanted):
                return lines, address

    async def silence(self, unwanted, seconds):
        """Whether nothing that starts with `unwanted` arrives for a while."""
        try:
            async with asyncio.timeout(seconds):
                await self.receive(unwanted)
        except TimeoutError:
            return True
        return False

    def send(self, lines, address, body=""):
        kind = ["Content-Type: application/sdp"] if body else []
        text = [*lines, *kind, f"Content-Length: {len(body)}", "", body]
        self.sock.sendto("\r\n".join(text).encode(), address)

    def answer(self, request, status, body="", tag="peer"):
        lines, address = request
        echo = [x for x in lines if x.split(":")[0].lower() in ECHOED]
        echo = [f"{x};tag={tag}" if x.lower().startswith("to:") else x for x in echo]
        self.send([f"SIP/2.0 {status}", *echo, self.contact], address, body)

    def invite(self, user, branch="z9hG4bK-one"):
        return [
            f"INVITE sip:{user}@127.0.0.1:5090 SIP/2.0",
            f"Via: SIP/2.0/UDP 127.0.0.1:{self.port};branch={branch}",
            f"From: <{self.uri}>;tag=caller",
            f"To: <sip:{user}@127.0.0.1>",
            "Call-ID: by-hand",
            "CSeq: 1 INVITE",
            "Max-Forwards: 70",
            self.contact,
        ]

    def ack(self, invite, answer):
        uri = header(answer, "contact").split("<")[1].split(">")[0]
        changed = {
            "via": f"Via: SIP/2.0/UDP 127.0.0.1:{self.port};branch=z9hG4bK-ack",
            "to": header(answer, "to"),
            "cseq": "CSeq: 1 ACK",
        }
        rest = [changed.get(x.split(":")[0].lower(), x) for x in invite[1:]]
        return [f"ACK {uri} SIP/2.0", *rest]


class SignallingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.phone = AsyncPhone(local("1001", "a", 46000), limits=Limits(max_calls=8))
        await self.phone.__aenter__()
        self.addAsyncCleanup(self.phone.close)
        self.peer = Peer()
        self.addCleanup(self.peer.sock.close)

    async def hang_up(self, call):
        closing = asyncio.ensure_future(call.hangup())
        self.peer.answer(await self.peer.receive("BYE"), "200 OK")
        await closing

    async def test_a_lost_invite_is_sent_again(self):
        call = await self.phone.dial(self.peer.uri)
        first, _ = await self.peer.receive("INVITE")  # as if it never arrived
        again = await self.peer.receive("INVITE")
        self.assertEqual(header(again[0], "cseq"), header(first, "cseq"))
        self.assertEqual(header(again[0], "via"), header(first, "via"))
        self.peer.answer(again, "200 OK", self.peer.sdp)
        await call.answered(timeout=5)
        await self.peer.receive("ACK")
        await self.hang_up(call)

    async def test_a_repeated_200_gets_another_ack(self):
        call = await self.phone.dial(self.peer.uri)
        invite = await self.peer.receive("INVITE")
        self.peer.answer(invite, "200 OK", self.peer.sdp)
        await self.peer.receive("ACK")  # lost: the peer repeats its 200
        self.peer.answer(invite, "200 OK", self.peer.sdp)
        await self.peer.receive("ACK")
        await call.answered(timeout=5)
        confirmed = [
            e
            for e in call.timeline
            if isinstance(e, Call.StateChanged) and e.state == "CONFIRMED"
        ]
        self.assertEqual(len(confirmed), 1)
        await self.hang_up(call)

    async def test_late_provisional_responses_change_nothing(self):
        call = await self.phone.dial(self.peer.uri)
        invite = await self.peer.receive("INVITE")
        self.peer.answer(invite, "183 Session Progress", self.peer.sdp)
        self.peer.answer(invite, "180 Ringing")
        self.peer.answer(invite, "200 OK", self.peer.sdp)
        self.peer.answer(invite, "180 Ringing")  # overtaken by the 200
        await call.answered(timeout=5)
        await asyncio.sleep(0.3)
        states = [e.state for e in call.timeline if isinstance(e, Call.StateChanged)]
        self.assertEqual(states[-1], "CONFIRMED")
        await self.hang_up(call)

    async def test_a_repeated_rejection_is_one_failure(self):
        call = await self.phone.dial(self.peer.uri)
        invite = await self.peer.receive("INVITE")
        for _ in range(2):
            self.peer.answer(invite, "486 Busy Here")
            await self.peer.receive("ACK")
        with self.assertRaises(CallFailed) as failure:
            await call.answered(timeout=5)
        self.assertEqual(failure.exception.code, 486)

    async def test_a_repeated_invite_is_one_call_and_200_waits_for_its_ack(self):
        incoming = []
        self.phone.on(AsyncPhone.Incoming)(lambda e: incoming.append(e.call))
        invite, address = self.peer.invite("1001"), ("127.0.0.1", 5090)
        for _ in range(3):  # the same transaction: one call
            self.peer.send(invite, address, self.peer.sdp)
        await until(lambda: incoming)
        await asyncio.sleep(0.2)
        self.assertEqual(len(incoming), 1)
        call = incoming[0]
        await call.answer()
        first, _ = await self.peer.receive("SIP/2.0 200")
        again, _ = await self.peer.receive("SIP/2.0 200")  # no ACK yet
        self.assertEqual(header(again, "to"), header(first, "to"))
        self.peer.send(self.peer.ack(invite, again), address)
        await until(lambda: call.state == "CONFIRMED")
        await asyncio.sleep(0.2)  # what was on its way
        self.assertTrue(await self.peer.silence("SIP/2.0 200", 4.5))
        await self.hang_up(call)
