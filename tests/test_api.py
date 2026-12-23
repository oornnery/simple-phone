import array
import asyncio
import contextlib
import copy
import dataclasses
import errno
import inspect
import itertools
import json
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
import weakref
from dataclasses import dataclass, replace
from pathlib import Path
from unittest import mock
from uuid import uuid4

import simple_phone
from simple_phone import (
    AsyncPhone,
    AuthFailed,
    Call,
    CallEnded,
    CallEvent,
    CallFailed,
    Limits,
    Phone,
    PhoneError,
    PoolTimeout,
    PortInUse,
    RegistrationFailed,
    Settings,
    Stats,
    Timeouts,
    TransportError,
    WaitTimeout,
)
from simple_phone.core.call import Call as Native
from simple_phone.core.config import MAX_ACCOUNTS, MAX_CALLS, NEXT_CALL
from simple_phone.core.profiles import ENDPOINT_FIELDS
from simple_phone.media import noise, rms, save_wav, silence, tone
from simple_phone.models import Native as PJError

API_DOC = Path(__file__).parents[1] / "docs/api.md"


def local(user, account_id, rtp_port, port=5090):
    return Settings(
        server="127.0.0.1",
        user=user,
        account_id=account_id,
        register=False,
        local_port=port,
        rtp_port=rtp_port,
        log_level=0,
    )


def collect(phone, kind):
    """Every `kind` event of `phone` from now on, in a list."""
    seen = []
    phone.on(kind)(seen.append)
    return seen


async def until(condition, timeout=5):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.02)


class SlowPeer:
    """A SIP peer on UDP that answers only when told to, in any order."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(5)
        self.uri = f"sip:slow@127.0.0.1:{self.sock.getsockname()[1]}"
        self.seen = set()  # Call-IDs: PJSIP retransmits over UDP

    async def receive(self):
        """The next new request, as (lines, address)."""
        while True:
            data, address = await asyncio.to_thread(self.sock.recvfrom, 65535)
            lines = data.decode().split("\r\n")
            call_id = next(x for x in lines if x.lower().startswith(("call-id:", "i:")))
            if call_id not in self.seen:
                self.seen.add(call_id)
                return lines, address

    def answer(self, request, code, *headers):
        lines, address = request
        names = ("via", "v", "from", "f", "to", "t", "call-id", "i", "cseq")
        echo = [x for x in lines if x.split(":")[0].strip().lower() in names]
        status = [f"SIP/2.0 {code} Test", *echo, *headers, "Content-Length: 0", "", ""]
        self.sock.sendto("\r\n".join(status).encode(), address)

    def send(self, method, uri, address, *headers, branch=None):
        """A request of its own."""
        request = (
            f"{method} {uri} SIP/2.0",
            f"Via: SIP/2.0/UDP {self.uri.partition('@')[2]};branch={branch or f'z9hG4bK{uuid4().hex}'}",
            f"CSeq: 1 {method}",
            f"Contact: <{self.uri}>",
            *headers,
            "Content-Length: 0",
            "",
            "",
        )
        self.sock.sendto("\r\n".join(request).encode(), address)

    def serve(self, refuse=lambda text: False):
        """Take every request, as a registrar does, but the ones to refuse
        (True) or to leave without an answer (None)."""

        def run():
            published = 0
            while self.sock.fileno() >= 0:
                try:
                    data, address = self.sock.recvfrom(65535)
                except OSError:  # closed, or nothing for a while
                    continue
                text = data.decode()
                request = text.split("\r\n"), address
                expires = re.search(r"(?mi)^Expires: *(\d+)", text)
                headers = [f"Expires: {expires[1]}"] if expires else []
                if text.startswith("REGISTER"):
                    contact = re.search(r"(?m)^Contact: *(.*?)\r?$", text)[1]
                    seconds = expires[1] if expires else "300"
                    headers = [f"Contact: {contact};expires={seconds}"]
                if text.startswith("PUBLISH"):
                    published += 1
                    headers.append(f"SIP-ETag: tag{published}")
                verdict = refuse(text)
                if verdict:
                    self.answer(request, 489)
                elif verdict is not None:
                    self.answer(request, 200, *headers)

        threading.Thread(target=run, daemon=True).start()


def publisher(server, user, account_id, rtp_port, **settings):
    """Settings of an account that keeps its presence on a SlowPeer."""
    port = server.sock.getsockname()[1]
    return replace(
        local(user, account_id, rtp_port),
        port=port,
        proxy=f"sip:127.0.0.1:{port};lr",
        register=True,
        publish=True,
        **settings,
    )


@dataclass(kw_only=True)
class Note(CallEvent):
    """An event of the application's own, for call.emit()."""

    text: str


class ApiTest(unittest.IsolatedAsyncioTestCase):
    """Real calls between two accounts of one local endpoint."""

    async def asyncSetUp(self):
        self.phone = AsyncPhone(local("1001", "a", 46000), limits=Limits(max_calls=8))
        await self.phone.__aenter__()
        self.addAsyncCleanup(self.phone.close)
        self.other = await self.phone.account(local("1002", "b", 46200))

    async def answer_with_echo(self):
        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            await event.call.answer(media="echo")

    async def test_audio_device_ids_are_list_positions(self):
        # No sound card in CI: then this only checks the call works.
        found = await self.phone.devices()
        self.assertEqual([d["id"] for d in found], list(range(len(found))))

    async def answer_mute_then_speak(self):
        """The far end answers with 3 s of silence, then a long greeting."""
        greeting = Path(tempfile.mkdtemp()) / "late.wav"
        save_wav(greeting, silence(3) + noise(6))

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            await event.call.answer(media="wav", wav=greeting)

    async def test_amd_waits_out_a_mute_answer(self):
        await self.answer_mute_then_speak()
        async with self.phone.call(self.other.uri) as call:
            amd = await call.amd(timeout=10, settle=3)
        self.assertEqual(amd.result, "machine", amd.reason)
        self.assertAlmostEqual(amd.leading_silence_ms, 3000, delta=300)
        results = [e.amd.result for e in call.timeline if isinstance(e, Call.Amd)]
        self.assertEqual(results, ["silence", "machine"])

    async def test_amd_limits_for_one_call(self):
        await self.answer_mute_then_speak()
        async with self.phone.call(self.other.uri) as call:
            amd = await call.amd(
                timeout=10, amd_initial_silence_ms=5000, amd_total_ms=8000
            )
        self.assertEqual(amd.result, "machine", amd.reason)  # no "silence" first
        with self.assertRaises(ValueError):
            async with self.phone.call(self.other.uri) as call:
                await call.amd(amd_greeting_ms=1)

    async def test_early_media_announcement_then_404_is_sit(self):
        announcement = Path(tempfile.mkdtemp()) / "announcement.wav"
        save_wav(announcement, noise(3))

        @self.other.on(AsyncPhone.Incoming)
        async def announce(event):
            await event.call.answer(183, media="wav", wav=announcement)
            await asyncio.sleep(2)
            await event.call.reject(404)

        call = await self.phone.dial(self.other.uri)
        amd = await call.amd(timeout=10)
        self.assertEqual(amd.result, "sit", amd.reason)
        self.assertIn("404", amd.reason)

    async def test_transcript_corrects_the_sound_verdict(self):
        class Voicemail:  # stands in for WhisperSTT
            async def transcribe(self, pcm, rate):
                return "Oi, aqui é a Ana. Deixe sua mensagem após o sinal."

        greeting = Path(tempfile.mkdtemp()) / "greeting.wav"
        save_wav(greeting, noise(6))

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            await event.call.answer(media="wav", wav=greeting)

        async with self.phone.call(self.other.uri) as call:
            with self.assertRaises(PhoneError):  # no STT: transcribe is refused
                await call.amd(transcribe=1)
            self.phone.stt = Voicemail()
            amd = await call.amd(timeout=10, transcribe=2)
        self.assertEqual(amd.result, "voicemail", amd.reason)  # sound alone: machine
        self.assertIn("Deixe sua mensagem", amd.raw["transcript"])
        results = [e.amd.result for e in call.timeline if isinstance(e, Call.Amd)]
        self.assertEqual(results, ["machine", "voicemail"])

    async def test_account_from_keyword_fields(self):
        third = await self.phone.account(user="1003")
        self.assertEqual(third.account_id, "1003")
        self.assertEqual(third.settings.rtp_port, 46400)  # 200 above the last
        self.assertEqual(third.settings.local_port, 5092)  # its own SIP port
        self.assertEqual(third.uri, "sip:1003@127.0.0.1:5092")

        @third.on(AsyncPhone.Incoming)
        async def answer(event):
            await event.call.answer()

        async with self.phone.call(third.uri) as call:
            self.assertEqual(call.state, "CONFIRMED")
        with self.assertRaises(ValueError):
            await self.phone.account(register=False)

    async def test_a_user_no_account_has_goes_to_the_port_it_reached(self):
        """A PBX may put the dialed number (a DID) in To, not the account's user."""
        self.assertEqual(self.other.settings.local_port, 5091)  # 5090 was taken
        caller = await self.phone.account(user="1003")
        for phone in (self.other, self.phone):
            port = phone.settings.local_port
            call = await caller.dial(f"sip:9839950000@127.0.0.1:{port}")
            incoming = await phone.incoming(timeout=5)
            await incoming.answer()
            await call.answered(timeout=5)
            await call.hangup()
            # the INVITE was logged before its call existed, for no account
            invite = next(
                e
                for e in incoming.timeline
                if isinstance(e, Call.Sip) and e.message.method == "INVITE"
            )
            self.assertEqual(invite.account_id, phone.account_id)

    async def test_call_scope_events_and_report(self):
        await self.answer_with_echo()
        digits = []

        @self.other.on(Call.Dtmf, digit="2")
        def two(event):
            digits.append(event.digit)

        async with self.phone.call(self.other.uri, headers={"X-Test": "api"}) as call:
            self.assertEqual(call.response.code, 200)
            self.assertIn("100", [str(m.code) for m in call.history])
            await call.dtmf("42")
            stats = await call.wait_for(Call.Stats, lambda e: e.stats.rx_packets >= 20)
            self.assertEqual(stats.stats.codec, "PCMA")
            self.assertIsNotNone(stats.stats.jitter_buffer_ms)
        report = call.report
        self.assertTrue(report.answered)
        self.assertEqual(call.trace.flow()[:2], ["INVITE", "100"])
        self.assertIn("BYE", call.trace.flow())
        self.assertEqual(digits, ["2"])
        self.assertEqual(self.other.errors, [])

    async def test_stream_details_dtmf_durations_and_levels(self):
        sound = Path(tempfile.mkdtemp()) / "noise.wav"
        save_wav(sound, noise(10))
        answered = []

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            answered.append(event.call)
            await event.call.answer(media="wav", wav=sound)  # we stay silent

        async with self.phone.call(self.other.uri) as call:
            await call.dtmf("42")  # RFC 4733
            await call.request(
                "INFO",
                "Signal=7\r\nDuration=250\r\n",
                content_type="application/dtmf-relay",
            )
            await call.wait_for(Call.Stats, lambda e: e.stats.rx_packets >= 50)
            levels = await call.levels()
        self.assertGreater(levels["rx"], 0)  # the far end's noise
        self.assertEqual(levels["tx"], 0)  # our silence
        far = await answered[0].ended()

        received = far.raw["dtmf_received"]
        # The INFO overtakes the 2, still sounding: each end finds its digit
        by_digit = {d["digit"]: d for d in received}
        self.assertEqual(sorted(by_digit), ["2", "4", "7"])
        self.assertEqual(by_digit["7"]["method"], "info")
        self.assertEqual(by_digit["7"]["duration_ms"], 250)
        for digit in "42":
            self.assertEqual(by_digit[digit]["method"], "rfc4733")
            self.assertGreater(by_digit[digit]["duration_ms"], 0)

        ours, theirs = call.report.raw["streams"][-1], far.raw["streams"][-1]
        self.assertIsNotNone(ours["ssrc"])
        self.assertEqual(ours["ssrc"], theirs["peer_ssrc"])
        self.assertEqual(theirs["ssrc"], ours["peer_ssrc"])
        self.assertEqual(
            (ours["direction"], ours["tx_pt"], ours["ptime_ms"]), ("sendrecv", 8, 20)
        )
        self.assertGreaterEqual(ours["tx_dtmf_pt"], 96)  # telephone-event is dynamic
        self.assertIsNotNone(ours["rx_ipdv_ms"])
        self.assertIsNotNone(ours["rx_raw_jitter_ms"])
        self.assertIn("min_delay_ms", ours["jitter_buffer"])
        self.assertIsNotNone(call.report.raw["connect_duration_ms"])

    async def test_each_digit_has_its_method_time_and_duration(self):
        await self.answer_with_echo()
        starts = collect(self.other, Call.Dtmf)
        ends = collect(self.other, Call.DtmfEnded)
        async with self.phone.call(self.other.uri) as call:
            sent = collect(self.phone, Call.DtmfSent)
            await call.dtmf("123")
            await until(lambda: len(ends) == 3)
            self.assertEqual([e.digit for e in sent], ["1", "2", "3"])
            for ours, start, end in zip(sent, starts, ends, strict=True):
                self.assertEqual((ours.digit, ours.method), (start.digit, "rfc4733"))
                self.assertEqual((end.digit, end.method), (start.digit, "rfc4733"))
                self.assertAlmostEqual(ours.at, start.at, delta=0.12)  # real pace
                self.assertAlmostEqual(end.duration_ms, ours.duration_ms, delta=40)

            await call.dtmf("45", method="info")
            await until(lambda: len(ends) == 5)
            for ours, end in zip(sent[3:], ends[3:], strict=True):
                self.assertEqual((ours.digit, ours.method), (end.digit, "info"))
                self.assertEqual(ours.duration_ms, end.duration_ms)

            await call.dtmf("67", method="inband")
            await self.phone._run(time.sleep, 0.5)  # the times hold when it is busy
            await until(lambda: len(sent) == 7)
            self.assertEqual(sent[-1].method, "inband")
            self.assertAlmostEqual(sent[6].at - sent[5].at, 0.2, delta=0.06)

            await call.dtmf("89")  # hung up before the 9
            await until(lambda: len(sent) == 8)
        self.assertEqual(call.dtmf_sent, "12345678")
        listed = [d["digit"] for d in call.report.raw["dtmf_sent"]]
        self.assertEqual("".join(listed), "12345678")

    async def test_a_digit_dropped_by_a_hold_is_not_reported_as_sent(self):
        answered = []

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            answered.append(event.call)
            await event.call.answer(media="echo")

        async with self.phone.call(self.other.uri) as call:
            far = answered[0]
            await call.dtmf("123456")
            await asyncio.sleep(0.6)
            await call.hold()  # PJSIP drops the digits left with the stream
            await call.unhold()
            await asyncio.sleep(1)
            self.assertIn(call.dtmf_sent, ("123", "1234"))
            # The far end replaces its stream in the middle of a digit, and
            # PJSIP may announce that digit again.
            received = far.dtmf_received
            self.assertEqual(set(received), set(call.dtmf_sent))
            before = call.dtmf_sent
            await far.hold()
            await asyncio.sleep(0.2)
            await call.dtmf("789")
            await asyncio.sleep(0.5)
            await far.unhold()
            await asyncio.sleep(1)
            self.assertEqual(call.dtmf_sent, before)
            self.assertEqual(far.dtmf_received, received)

    async def test_sent_digits_keep_the_real_pace_with_another_ptime(self):
        await self.phone.close()
        settings = replace(local("1001", "a", 46000), ptime=60)
        async with AsyncPhone(settings) as phone:
            other = await phone.account(user="1002")
            other.on(AsyncPhone.Incoming)(lambda e: e.call.answer(media="echo"))
            sent, starts = collect(phone, Call.DtmfSent), collect(other, Call.Dtmf)
            async with phone.call(other.uri) as call:
                await call.dtmf("123456")
                await until(lambda: len(starts) == 6)
        for ours, theirs in zip(sent, starts, strict=True):
            self.assertAlmostEqual(ours.at, theirs.at, delta=0.12)

    async def test_inband_digits_wait_during_a_hold(self):
        await self.answer_with_echo()
        async with self.phone.call(self.other.uri) as call:
            await call.dtmf("123456", method="inband")
            await call.dtmf("789")  # behind them, and the hold drops it
            await asyncio.sleep(0.3)
            await call.hold()
            await asyncio.sleep(0.1)
            held = call.dtmf_sent
            self.assertLess(len(held), 6)
            await asyncio.sleep(1)
            self.assertEqual(call.dtmf_sent, held)
            await call.unhold()
            await until(lambda: call.dtmf_sent == "123456")
            await asyncio.sleep(0.6)
            self.assertEqual(call.dtmf_sent, "123456")

    async def test_inband_and_rfc4733_digits_go_out_one_after_the_other(self):
        await self.answer_with_echo()
        events = collect(self.other, Call.Dtmf)
        async with self.phone.call(self.other.uri) as call:
            for order in (("rfc4733", "inband"), ("inband", "rfc4733")):
                with self.subTest(order=order):
                    before = len(events), len(call.dtmf_sent)
                    loud = []

                    async def hear(loud=loud):
                        async for frame in call.audio():  # the tones, back
                            if rms(frame.pcm) > 100:
                                loud.append(frame)

                    hearing = asyncio.ensure_future(hear())
                    await asyncio.sleep(0)  # listen first
                    for digits, method in zip(("123", "456"), order, strict=True):
                        await call.dtmf(digits, method=method)
                    # 3 tones of 0.1 s are 15 frames; RTP events cover the audio
                    await until(lambda loud=loud: len(loud) > 11)
                    await until(lambda n=before[0]: len(events) == n + 3)
                    await until(lambda n=before[1]: len(call.dtmf_sent) == n + 6)
                    hearing.cancel()
                    self.assertEqual(call.dtmf_sent[before[1] :], "123456")

    async def test_rejected_call_raises_with_code(self):
        call = await self.phone.dial(self.other.uri)
        incoming = await self.other.incoming(timeout=5)
        invite = await incoming.wait_for(
            Call.Sip, lambda e: e.message.method == "INVITE"
        )
        self.assertTrue(invite.message.has_sdp)
        await incoming.reject(486)
        with self.assertRaises(CallFailed) as failure:
            await call.answered(timeout=5)
        self.assertEqual(failure.exception.code, 486)
        self.assertFalse((await call.ended(timeout=5)).answered)

    async def test_call_scope_raises_when_not_answered(self):
        @self.other.on(AsyncPhone.Incoming)
        async def busy(event):
            await event.call.reject(603)

        with self.assertRaises(CallFailed) as failure:
            async with self.phone.call(self.other.uri):
                pass
        self.assertEqual(failure.exception.code, 603)

    async def test_requests_and_messages_outside_and_inside_a_call(self):
        await self.answer_with_echo()
        received = []
        self.other.on(AsyncPhone.Message)(received.append)
        self.assertEqual((await self.phone.options(self.other.uri)).code, 200)
        self.assertEqual((await self.phone.message(self.other.uri, "café")).code, 200)
        await asyncio.sleep(0.2)
        self.assertEqual([m.body for m in received], ["café"])

        async with self.phone.call(self.other.uri) as call:
            info = await call.request(
                "INFO", "Signal=5", content_type="application/dtmf-relay"
            )
            self.assertEqual((info.method, info.code), ("INFO", 200))
            # Each request waits for its own transaction
            both = await asyncio.gather(call.request("INFO"), call.request("INFO"))
            ids = {info.request_id, *(t.request_id for t in both)}
            self.assertEqual(len(ids), 3)
            self.assertNotIn(0, ids)
            # PJSIP reuses the memory of a finished transaction: not its number
            done = [e for e in call.timeline if isinstance(e, Call.Transaction)]
            invite = {e.request_id for e in done if e.method == "INVITE"}
            self.assertTrue(invite)
            self.assertFalse(invite & ids)

    async def test_responses_pair_with_their_requests(self):
        peer = SlowPeer()
        self.addCleanup(peer.sock.close)
        # Two OPTIONS at once, answered in reverse order
        first = asyncio.ensure_future(self.phone.options(peer.uri))
        a = await peer.receive()
        second = asyncio.ensure_future(self.phone.options(peer.uri))
        b = await peer.receive()
        peer.answer(b, 486)
        peer.answer(a, 200)
        self.assertEqual(((await first).code, (await second).code), (200, 486))

        # A late answer to a request that gave up is not the next one's
        late = asyncio.ensure_future(self.phone.options(peer.uri, timeout=0.3))
        c = await peer.receive()
        with self.assertRaises(WaitTimeout):
            await late
        following = asyncio.ensure_future(self.phone.options(peer.uri))
        d = await peer.receive()
        peer.answer(c, 500)
        peer.answer(d, 200)
        self.assertEqual((await following).code, 200)

    async def test_events_stream_and_invalid_target(self):
        await self.answer_with_echo()
        seen = []

        async def watch():
            async for event in self.phone.events(Call.StateChanged):
                seen.append(event.state)
                if event.state == "DISCONNECTED":
                    return

        watcher = asyncio.create_task(watch())
        async with self.phone.call(self.other.uri):
            pass
        await asyncio.wait_for(watcher, 5)
        self.assertEqual(seen[0], "CALLING")
        self.assertIn("CONFIRMED", seen)
        with self.assertRaises(ValueError):
            await self.phone.dial("sip:not a uri")

    async def test_wait_for_times_out(self):
        await self.answer_with_echo()
        async with self.phone.call(self.other.uri) as call:
            with self.assertRaises(WaitTimeout):
                await call.wait_for(Call.Dtmf, timeout=0.3)

    async def test_rtp_flows_on_every_call_after_early_media(self):
        # Regression: a silent leg left the sound device idle, PJSIP closed it
        # and later calls sent no RTP; answer(media=) after 183 was ignored.
        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            await event.call.answer(183)
            await asyncio.sleep(0.3)
            await event.call.answer(media="echo")

        for _ in range(3):
            async with self.phone.call(self.other.uri) as call:
                event = await call.wait_for(
                    Call.Stats, lambda e: e.stats.rx_packets >= 20
                )
                self.assertGreaterEqual(event.stats.rx_packets, 20)
            await asyncio.sleep(1.5)  # longer than PJSIP's 1 s idle close

    async def test_conference_dump_duration_and_attended_transfer(self):
        await self.answer_with_echo()
        third = await self.phone.account(local("1003", "c", 46400))

        @third.on(AsyncPhone.Incoming)
        async def answer(event):
            await event.call.answer(media="echo")

        to_b = await self.phone.dial(self.other.uri)
        to_c = await self.phone.dial(third.uri)
        await to_b.answered()
        await to_c.answered()
        await asyncio.sleep(0.3)
        self.assertGreater(to_b.duration, 0.2)
        self.assertIn("PCMA", await to_b.dump())
        await to_b.conference(to_c)
        await to_b.conference(to_c, enabled=False)

        moved = {}

        @self.other.on(AsyncPhone.Transferred)
        @third.on(AsyncPhone.Transferred)
        async def keep(event):
            moved[event.phone] = event

        await to_b.attended_transfer(to_c)
        status = await to_b.wait_for(Call.TransferStatus, lambda e: e.final)
        self.assertTrue(status.success, status)
        await to_c.ended(5)  # b's INVITE with Replaces took c's leg
        await to_b.hangup()  # the transferor leaves after the NOTIFY 200
        self.assertEqual(to_b.duration, to_b.report.connected_seconds)

        # b and c each got a Call for the call the transfer started
        out, into = moved[self.other], moved[third]
        self.assertEqual(
            (out.call.incoming, into.call.incoming), (False, True), (out, into)
        )
        self.assertEqual(out.origin.call_id, to_b.call_id)
        self.assertEqual(into.origin.call_id, to_c.call_id)
        await out.call.answered()
        self.assertEqual(into.call.call_id, out.call.call_id)
        await into.call.hangup()
        await out.call.ended(5)
        self.assertIsNotNone(into.call.report)

    async def test_hold_unhold_emit_and_session_options(self):
        third = await self.phone.account(
            replace(
                local("1003", "c", 46400),
                prack="mandatory",
                session_timer="always",
                mwi=True,
            )
        )

        @third.on(AsyncPhone.Incoming)
        async def answer(event):
            await event.call.answer(media="echo")

        seen = []
        self.phone.on(Note)(seen.append)
        async with self.phone.call(third.uri) as call:
            self.assertTrue((await call.hold()).held)
            self.assertFalse((await call.unhold()).held)  # right after hold()
            call.emit(Note(text="café"))
            event = await call.wait_for(Note)
        self.assertIs(event.call, call)
        self.assertEqual([e.text for e in seen], ["café"])
        self.assertIn("PRACK", call.trace.flow())  # c requires 100rel
        self.assertIn("session-expires", call.response.headers)

        # An unsolicited NOTIFY, as a PBX sends when voicemail arrives
        mwi = []
        third.on(AsyncPhone.Mwi)(mwi.append)
        await self.phone.request(
            "NOTIFY",
            third.uri,
            "Messages-Waiting: yes\r\nVoice-Message: 2/8 (0/0)\r\n",
            headers={"Event": "message-summary", "Subscription-State": "active"},
            content_type="application/simple-message-summary",
        )
        await asyncio.sleep(0.1)
        self.assertTrue(mwi[0].waiting)
        self.assertIn("Voice-Message: 2/8", mwi[0].body)

    def test_invalid_session_options(self):
        with self.assertRaises(ValueError):
            Settings(server="x", user="1", prack="yes")
        with self.assertRaises(ValueError):
            Settings(server="x", user="1", session_timer="on")

    async def test_real_time_text(self):
        c = await self.phone.account(replace(local("1003", "c", 46400), text=True))
        d = await self.phone.account(replace(local("1004", "d", 46600), text=True))
        answered = []

        @d.on(AsyncPhone.Incoming)
        async def answer(event):
            answered.append(event.call)
            await event.call.answer()

        async with c.call(d.uri) as call:
            sdp = next(m for m in call.trace if m.method == "INVITE").raw
            self.assertIn("m=text", sdp)
            await call.send_text("olx\ba")
            await until(lambda: answered[0].text_received == "ola")

    async def test_no_text_stream_by_default(self):
        await self.answer_with_echo()
        async with self.phone.call(self.other.uri) as call:
            invite = next(m for m in call.trace if m.method == "INVITE")
            self.assertNotIn("m=text", invite.raw)
            with self.assertRaises(PhoneError):
                await call.send_text("x")

    async def test_presence_typing_and_dialog_state(self):
        presence = collect(self.other, AsyncPhone.Presence)
        await self.other.subscribe(self.phone.uri)
        await until(lambda: presence and presence[-1].online is False)  # default
        await self.phone.set_presence(True)
        await until(lambda: presence[-1].online)
        await self.phone.set_presence(False, "in a meeting")
        await until(
            lambda: presence[-1].note == "in a meeting"
        )  # may follow a bare offline
        self.assertIs(presence[-1].online, False)
        for activity in ("busy", "away", None):
            await self.phone.set_presence(True, activity=activity)
            await until(lambda: presence[-1].activity == activity)  # noqa: B023
            self.assertTrue(presence[-1].online)
        with self.assertRaises(ValueError):
            await self.phone.set_presence(True, activity="asleep")
        await self.other.unsubscribe(self.phone.uri)

        typing = collect(self.other, AsyncPhone.Typing)
        await self.phone.typing(self.other.uri)
        await until(lambda: typing)
        self.assertTrue(typing[0].typing)

        # BLF: the NOTIFY a PBX sends for a watched extension
        blf = collect(self.other, AsyncPhone.DialogState)
        xml = (
            '<dialog-info entity="sip:2000@pbx" state="full" version="1">'
            '<dialog id="1"><state>early</state></dialog></dialog-info>'
        )
        with contextlib.suppress(WaitTimeout):  # PJSUA ignores it: no subscription
            await self.phone.request(
                "NOTIFY",
                self.other.uri,
                xml,
                headers={"Event": "dialog", "Subscription-State": "active"},
                content_type="application/dialog-info+xml",
                timeout=1,
            )
        await until(lambda: blf)
        self.assertEqual((blf[0].uri, blf[0].state), ("sip:2000@pbx", "early"))

    async def test_rejected_incoming_and_nat_without_stun(self):
        rejected = collect(self.other, AsyncPhone.Rejected)
        call = await self.phone.dial(self.other.uri, headers={"Require": "foo"})
        with self.assertRaises(CallFailed):
            await call.answered(timeout=5)
        await until(lambda: rejected)
        self.assertEqual(rejected[0].code, 420)
        with self.assertRaises(PhoneError):
            await self.phone.nat_type()

    async def test_ip_changed(self):
        await self.phone.ip_changed()

    async def test_dial_all_reports_each_target(self):
        await self.answer_with_echo()

        async def handle(call):
            await call.answered(timeout=2)
            return "ok"

        results = await self.phone.dial_all(
            [self.other.uri, "sip:9@127.0.0.1:5999", self.other.uri], handle
        )
        self.assertEqual([r for _, r in results][::2], ["ok", "ok"])
        self.assertIsInstance(results[1][1], WaitTimeout)


class PublishTimeoutTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_closed_account_gives_its_timeout_to_no_other(self):
        for unanswered in (("PUBLISH",), ("PUBLISH", "REGISTER")):
            with self.subTest(unanswered=unanswered):
                await self.close_without_answer(unanswered)

    async def close_without_answer(self, unanswered):
        server = SlowPeer()
        self.addCleanup(server.sock.close)
        silent, got = {("1004", "PUBLISH")}, []

        def refuse(text):
            user = re.search(r"From: .*?sip:(\d+)@", text)
            request = (user and user[1], text.split()[0])
            got.append(request)
            return None if request in silent else False

        server.serve(refuse)
        timers = {"sip_t1_ms": 100, "sip_t2_ms": 200, "sip_timeout_ms": 2500}
        main = replace(local("1001", "a", 46000), **timers)
        async with AsyncPhone(main) as phone:

            async def opened(*args):
                account = await phone.account(publisher(server, *args, **timers))
                return account, collect(account, AsyncPhone.PublishFailed)

            closed, _ = await opened("1003", "c", 46200)
            waiting, failed = await opened("1004", "d", 46400)
            await closed.set_presence(True)
            await until(lambda: ("1003", "PUBLISH") in got)
            await asyncio.sleep(0.2)
            silent.update(("1003", method) for method in unanswered)
            closing = time.monotonic()
            if "REGISTER" in unanswered:
                await closed.set_presence(True, "back")
                await closed.register()
            await closed.close()  # its last PUBLISH gets no answer
            await asyncio.sleep(closing + 1.2 - time.monotonic())
            await waiting.set_presence(True)
            # In the place the closed one had, and waiting when that one times out
            silent.add(("1005", "PUBLISH"))
            reopened, lost = await opened("1005", "e", 46600)
            await reopened.set_presence(True)
            await until(lambda: ("1005", "PUBLISH") in got)
            await asyncio.sleep(closing + 3 - time.monotonic())
            silent.clear()  # the retransmissions are answered, in time
            await asyncio.sleep(1)
            self.assertEqual((failed, lost), ([], []))


class LimitsTest(unittest.IsolatedAsyncioTestCase):
    async def test_slots_and_pacing(self):
        limits = Limits(max_calls=1, calls_per_second=5)  # one dialed call at once
        async with AsyncPhone(local("1001", "a", 46000), limits=limits) as phone:
            phone.on(AsyncPhone.Incoming)(lambda e: e.call.answer(media="echo"))
            caller = await phone.account(local("1002", "b", 46200))
            started = time.monotonic()
            first = await caller.dial(phone.uri)
            await first.answered(timeout=5)
            caller.timeouts = Timeouts(pool=0.5)
            with self.assertRaises(PoolTimeout):
                await caller.dial(phone.uri)  # both slots are busy
            await first.hangup()
            second = await caller.dial(phone.uri)  # a slot is free again
            await second.answered(timeout=5)
            await second.hangup()
            self.assertGreaterEqual(time.monotonic() - started, 0.2)  # 5 per second

    async def test_an_account_keeps_its_pace_after_waiting_for_the_phone(self):
        for limits in (Limits(max_calls=3), Limits(max_calls=9, calls_per_second=20)):
            async with AsyncPhone(local("1001", "a", 46000), limits=limits) as phone:
                phone.on(AsyncPhone.Incoming)(lambda e: e.call.answer(media="echo"))
                slow = await phone.account(
                    local("1002", "b", 46200),
                    limits=Limits(max_calls=3, calls_per_second=2),
                )
                sent, acquire = [], phone._hub.acquire

                async def timed(call, timeout):  # not dial(): the engine may be late
                    await acquire(call, timeout)  # noqa: B023
                    sent.append(time.monotonic())  # noqa: B023

                busy = [await phone.dial(phone.uri) for _ in range(3)]
                for call in busy:
                    await call.answered()
                phone._hub.acquire = timed
                waiting = [asyncio.create_task(slow.dial(phone.uri)) for _ in range(3)]
                await asyncio.sleep(1.2)  # their turns pass, with no slot
                for call in busy:
                    await call.hangup()
                await asyncio.gather(*waiting)
                self.assertEqual(len(sent), 3)
                for before, after in itertools.pairwise(sorted(sent)):
                    self.assertGreater(after - before, 0.4)

    async def test_an_account_with_limits_of_its_own(self):
        limits = Limits(max_calls=3)
        async with AsyncPhone(local("1001", "a", 46000), limits=limits) as phone:
            phone.on(AsyncPhone.Incoming)(lambda e: e.call.answer(media="echo"))
            small = await phone.account(
                local("1002", "b", 46200), limits=Limits(max_calls=1)
            )
            slow = await phone.account(
                local("1003", "c", 46400),
                limits=Limits(max_calls=5, calls_per_second=1),
            )
            other = await phone.account(local("1004", "d", 46600))
            for account in (small, slow, other):
                account.timeouts = Timeouts(pool=0.5)

            first = await small.dial(phone.uri)
            with self.assertRaises(PoolTimeout):
                await small.dial(phone.uri)  # its one slot is busy
            second = await other.dial(phone.uri)  # and another account dials
            await second.hangup()

            # Waiting for its own pacing, an account holds no slot of the phone.
            queue = [asyncio.create_task(slow.dial(phone.uri)) for _ in range(3)]
            await asyncio.sleep(0.2)
            self.assertEqual([task.done() for task in queue], [True, False, False])
            third = await other.dial(phone.uri)
            with self.assertRaises(PoolTimeout):  # inside the 3 of the phone
                await other.dial(phone.uri)
            for call in (first, third):
                await call.hangup()
            started = time.monotonic()
            calls = await asyncio.gather(*queue)
            self.assertGreater(time.monotonic() - started, 0.5)
            await asyncio.gather(*(call.hangup() for call in calls))

            task = asyncio.create_task(small.dial(phone.uri))
            await asyncio.sleep(0)
            task.cancel()  # a dial given up gives its slot back
            with contextlib.suppress(asyncio.CancelledError):
                await task
            async with small.call(phone.uri):
                pass
            self.assertEqual(sum(phone._hub.queued.values()), 0)

    async def test_64_accounts_and_80_call_legs(self):
        limits = Limits(max_calls=128)
        async with AsyncPhone(local("1001", "a", 20000), limits=limits) as phone:
            accounts = [phone]
            for i in range(1, 64):  # RTP ranges 200 apart: 20000 to 32600
                accounts.append(
                    await phone.account(user=f"{2000 + i}", account_id=f"n{i}")
                )
            with self.assertRaisesRegex(ValueError, "At most 64 accounts"):
                await phone.account(user="2999", account_id="one-too-many")

            callee = accounts[1]
            callee.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
            # 40 calls with both ends here: 80 calls on one endpoint
            calls = await asyncio.gather(*(phone.dial(callee.uri) for _ in range(40)))
            await asyncio.gather(*(c.answered(timeout=15) for c in calls))
            self.assertEqual({c.state for c in calls}, {"CONFIRMED"})
            await asyncio.gather(*(c.hangup() for c in calls))


class ContractTest(unittest.IsolatedAsyncioTestCase):
    """What an application builds on: capabilities, kinds of error, and an
    account that closes on its own."""

    async def test_capabilities_match_the_build(self):
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            found = await phone.capabilities()
        self.assertEqual(found.platform, sys.platform)
        self.assertTrue(found.pjsip_version.startswith("2.18"), found.pjsip_version)
        self.assertEqual(
            (found.max_calls, found.max_accounts), (MAX_CALLS, MAX_ACCOUNTS)
        )
        self.assertEqual(found.tls, "tls" in found.transports)
        self.assertEqual(found.transports[:2], ("udp", "tcp"))
        self.assertTrue(found.srtp)
        self.assertFalse(found.video)  # built with --disable-video
        self.assertTrue(any(c.startswith("PCMA/") for c in found.codecs), found.codecs)
        with self.assertRaises(AttributeError):
            found.tls = True  # a snapshot: frozen

    def test_every_public_method_says_what_it_returns(self):
        missing = []
        public = [getattr(simple_phone, name) for name in simple_phone.__all__]
        for name, cls in ((c.__name__, c) for c in public if inspect.isclass(c)):
            for attribute, value in vars(cls).items():
                value = getattr(value, "fget", None) or getattr(
                    value, "__func__", value
                )
                if (
                    inspect.isfunction(value)
                    and not attribute.startswith("_")
                    and "return" not in value.__annotations__
                ):
                    missing.append(f"{name}.{attribute}")
        self.assertEqual(missing, [])

    @unittest.skipUnless(API_DOC.is_file(), "the docs are not in a wheel test")
    def test_docs_say_when_each_setting_takes_effect(self):
        section = API_DOC.read_text(encoding="utf-8")
        section = section.split("### When a setting takes effect", 1)[1]
        rows = [
            set(re.findall(r"`([a-z_0-9]+)`", row.split("|")[2]))
            for row in section.split("\n## ", 1)[0].splitlines()
            if row.startswith("|") and "`" in row
        ]
        every = {field.name for field in dataclasses.fields(Settings)}
        self.assertEqual(set().union(*rows), every)
        self.assertEqual(set().union(*rows[:-2]), NEXT_CALL)  # call and next call
        devices = {"capture_device", "playback_device"}  # shared, yet per call
        self.assertEqual(rows[-1], ENDPOINT_FIELDS - devices)  # the phone's

    async def test_configure_changes_the_next_call_and_the_settings(self):
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            other = await phone.account(local("1002", "b", 46200))
            other.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
            await other.configure(media="echo", amd_greeting_ms=1500)
            self.assertEqual(other.settings.media, "echo")
            self.assertEqual(phone.settings.media, "silent")  # its own account only
            async with phone.call(other.uri) as call:
                (far,) = [c for c in phone._hub.calls.values() if c.incoming]
                config = await phone._run(lambda: phone._endpoint.calls[far.ref].config)
                self.assertEqual(config.media, "echo")
                self.assertEqual(config.amd_greeting_ms, 1500)
                self.assertEqual(call.state, "CONFIRMED")
            with self.assertRaises(ValueError):
                await other.configure(transport="tcp")  # needs the phone reopened

    async def test_a_kept_error_does_not_keep_the_native_call(self):
        """Destroyed after the phone closed, it crashes the process on Windows."""
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            other = await phone.account(local("1002", "b", 46200))
            other.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
            async with phone.call(other.uri) as call:
                native = await phone._run(
                    lambda: weakref.ref(phone._endpoint.calls[call.ref])
                )
                try:  # answered already: the core refuses, from a method of the call
                    await call._do(lambda core: core.configure({"media": "echo"}))
                except Exception as error:  # noqa: BLE001 - kept, as dial_all() does
                    kept = error
            self.assertIsNone(native())
        self.assertIn("before answering", str(kept))

    async def test_errors_say_their_kind_and_the_native_cause(self):
        taken = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        taken.bind(("0.0.0.0", 5093))  # noqa: S104 - where PJSIP binds too
        self.addCleanup(taken.close)
        with self.assertRaises(PortInUse) as port:
            async with AsyncPhone(local("1001", "a", 46000, port=5093)):
                pass
        self.assertEqual(port.exception.kind, "port")
        self.assertEqual(port.exception.native.status, 120000 + errno.EADDRINUSE)
        self.assertIsInstance(port.exception, TransportError)

        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            tls = (await phone.capabilities()).tls
            other = await phone.account(local("1002", "b", 46200))
            other.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
            async with phone.call(other.uri) as call:
                pass
            with self.assertRaises(CallEnded) as ended:
                await call.dtmf("1")
            self.assertEqual(
                (ended.exception.kind, ended.exception.native), ("ended", None)
            )
        if not tls:  # the published wheels: no TLS in the build
            with self.assertRaises(TransportError) as unsupported:
                async with AsyncPhone(
                    replace(local("1001", "a", 46000), transport="tls")
                ):
                    pass
            self.assertEqual(unsupported.exception.kind, "transport")
            self.assertEqual(unsupported.exception.native.status, 171060)

    async def test_an_account_closes_without_stopping_the_others(self):
        async with AsyncPhone(
            local("1001", "a", 46000), limits=Limits(max_calls=8)
        ) as phone:
            b = await phone.account(user="1002")
            c = await phone.account(user="1003")
            b.on(AsyncPhone.Incoming)(lambda e: e.call.answer(media="echo"))
            call = await phone.dial(b.uri)
            await call.answered(timeout=5)
            port = c.settings.local_port

            await c.close()  # idle account: the call between a and b goes on
            await asyncio.sleep(0.3)
            self.assertEqual(call.state, "CONFIRMED")
            free = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            free.bind(("0.0.0.0", port))  # noqa: S104 - its SIP port is free again
            free.close()
            with self.assertRaises(PhoneError):
                await c.dial(phone.uri)  # a closed account is not open

            again = await phone.account(user="1003")  # same id, same port
            self.assertEqual(again.settings.local_port, port)

            await b.close()  # an account in a call: the call ends
            await call.ended(timeout=5)
            again.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
            async with phone.call(again.uri) as second:  # the phone still works
                self.assertEqual(second.state, "CONFIRMED")
            self.assertEqual(phone.errors, [])

    async def test_a_phone_without_an_account_opens_and_closes_each_one(self):
        shared = {"log_level": 0, "register": False, "local_port": 5090}
        limits = Limits(max_calls=8)
        async with AsyncPhone(rtp_port=46000, limits=limits, **shared) as phone:
            with self.assertRaisesRegex(PhoneError, r"phone\.account\(\)"):
                await phone.dial("sip:1001@127.0.0.1")
            with self.assertRaisesRegex(ValueError, "server and user"):
                await phone.account(user="1001")  # there is no server to keep
            self.assertTrue(await phone.capabilities())

            a = await phone.account(server="127.0.0.1", user="1001")
            self.assertEqual(
                (a.settings.local_port, a.settings.rtp_port), (5090, 46000)
            )
            with self.assertRaises(PhoneError):  # not in the name of the account
                await phone.dial(a.uri)
            b = await phone.account(server="127.0.0.1", user="1002")
            c = await phone.account(server="127.0.0.1", user="1003")
            for account in (a, b):
                account.on(AsyncPhone.Incoming)(lambda e: e.call.answer(media="echo"))
            async with c.call(b.uri) as call:
                await a.close()  # the first one opened
                a = await phone.account(server="127.0.0.1", user="1001", codec="PCMU")
                a.on(AsyncPhone.Incoming)(lambda e: e.call.answer(media="echo"))
                async with c.call(a.uri) as second:
                    self.assertEqual(second.state, "CONFIRMED")
                self.assertEqual(call.state, "CONFIRMED")
            for account in (a, b, c):  # and with none left, it opens again
                await account.close()
            d = await phone.account(server="127.0.0.1", user="1004")
            self.assertEqual(d.settings.local_port, 5090)
            self.assertEqual(phone.errors, [])
        with self.assertRaisesRegex(ValueError, "server and user"):
            AsyncPhone(user="1001")

    async def test_a_registered_account_opens_again_at_once(self):
        server = SlowPeer()
        self.addCleanup(server.sock.close)
        server.serve()
        port = server.sock.getsockname()[1]
        async with AsyncPhone(
            log_level=0, local_port=5090, rtp_port=46000, port=port
        ) as phone:
            with self.assertRaisesRegex(ValueError, "server and user"):
                await phone.account(Settings())
            a = await phone.account(server="127.0.0.1", user="1001")
            closing = asyncio.create_task(a.close())
            await asyncio.sleep(0)
            closing.cancel()  # the core closes it all the same
            await asyncio.wait({closing})
            for _ in range(3):  # the unregister may still hold the port
                a = await phone.account(server="127.0.0.1", user="1001")
                self.assertTrue(a.registered)
                self.assertEqual(a.settings.port, port)  # as in the phone
                await a.close()
            self.assertEqual(phone.errors, [])

    async def test_a_port_of_another_program_is_always_an_error(self):
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as taken:
                taken.bind(("0.0.0.0", 0))
                port = taken.getsockname()[1]
                for _ in range(2):  # the first failure does not make it ours
                    with self.assertRaises(PortInUse):
                        await phone.account(user="1002", local_port=port)

    async def test_accounts_open_while_another_one_reopens(self):
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            account = await phone.account(user="1002")
            _, again, new = await asyncio.gather(
                account.close(), phone.account(user="1002"), phone.account(user="1003")
            )
            ports = {p.settings.local_port for p in (phone, again, new)}
            self.assertEqual(len(ports), 3)

    async def test_an_account_closes_with_its_block(self):
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            with self.assertRaises(ZeroDivisionError):
                async with await phone.account(local("1002", "b", 46200)) as other:
                    self.assertIn("b", phone._hub.phones)
                    1 / 0  # noqa: B018 - an error inside the block
            self.assertNotIn("b", phone._hub.phones)
            with self.assertRaises(PhoneError):  # closed: it cannot come back
                async with other:
                    pass
            await phone.account(local("1002", "b", 46200))  # its port is free
            self.assertIn("b", phone._hub.phones)

    async def test_a_closed_phone_is_not_registered(self):
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            other = await phone.account(local("1002", "b", 46200))
            phone.registered = other.registered = True  # as a registrar would
        self.assertEqual((phone.registered, other.registered), (False, False))

    async def test_a_slow_close_warns_with_what_pjsip_said(self):
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            engine, endpoint = phone._hub.engine, phone._endpoint
            with self.assertWarnsRegex(RuntimeWarning, "(?s)still closing.*last lines"):
                engine.stop(timeout=0)  # does not wait: PJSIP is still closing
        self.assertTrue(any("PJSUA destroyed" in line for line in endpoint.closing))

    async def test_an_account_reopens_while_it_is_still_closing(self):
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            alice = await phone.account(user="1002")
            bob = await phone.account(user="1003")
            # a range in use is never given again, even after a close
            _, again = await asyncio.gather(alice.close(), phone.account(user="1002"))
            ranges = sorted(
                (p.settings.rtp_port, p.settings.rtp_port + p.settings.rtp_range)
                for p in (phone, bob, again)
            )
            for (_, end), (start, _) in itertools.pairwise(ranges):
                self.assertGreater(start, end)
            again.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
            async with phone.call(again.uri):
                pass
            self.assertEqual(phone.errors, [])


class CancellationTest(unittest.IsolatedAsyncioTestCase):
    """Cancelling the task inside an action leaves no call, no player and no
    slot behind; the action already sent to PJSIP still runs."""

    async def asyncSetUp(self):
        self.phone = AsyncPhone(local("1001", "a", 46000), limits=Limits(max_calls=8))
        await self.phone.__aenter__()
        self.addAsyncCleanup(self.phone.close)
        self.other = await self.phone.account(user="1002")

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            with contextlib.suppress(PhoneError):  # the caller may be gone already
                await event.call.answer(media="echo")

        self.wav = Path(tempfile.mkdtemp()) / "noise.wav"
        save_wav(self.wav, noise(2))

    async def cancelled(self, action, after):
        """Cancel action() `after` seconds in; its result if it had finished."""
        task = asyncio.create_task(action())
        await asyncio.sleep(after)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            return await task

    async def native(self, function):
        endpoint = self.phone._endpoint
        return await self.phone._run(lambda: function(endpoint))

    async def idle(self):
        async with asyncio.timeout(5):
            while self.phone._hub.calls or await self.native(lambda e: len(e.calls)):
                await asyncio.sleep(0.02)

    async def test_dial_and_call(self):
        async def scope():
            async with self.phone.call(self.other.uri):
                await asyncio.sleep(10)

        for after in (0, 0.002, 0.02, 0.2):
            for action in (lambda: self.phone.dial(self.other.uri), scope):
                call = await self.cancelled(action, after)
                if call is not None:  # dial() had returned: the call is ours
                    await call.hangup()
                await self.idle()
                self.assertEqual(self.phone._hub.outgoing(), 0)
        async with self.phone.call(self.other.uri) as call:  # still works
            self.assertEqual(call.state, "CONFIRMED")
        self.assertEqual(self.phone.errors, [])

    async def test_play_audio_and_hangup(self):
        async def listen(call):
            async for _ in call.audio():
                pass

        for after in (0, 0.002, 0.02, 0.2):
            call = await self.phone.dial(self.other.uri)
            await call.answered(timeout=5)
            await self.cancelled(lambda: call.play(self.wav), after)  # noqa: B023
            await self.cancelled(lambda: listen(call), after)  # noqa: B023
            ref = call.ref

            def extras(endpoint):
                native = endpoint.calls[ref]  # noqa: B023
                return len(native.plays) + len(native.taps)

            async with asyncio.timeout(5):
                while await self.native(extras):
                    await asyncio.sleep(0.02)
            await self.cancelled(call.hangup, after)  # still hangs up
            await call.ended(timeout=5)
            await self.idle()

    async def test_answer(self):
        quiet = await self.phone.account(user="1003")  # nothing answers for it
        for after in (0, 0.002, 0.05):
            call = await self.phone.dial(quiet.uri)
            incoming = await quiet.incoming(timeout=5)
            await self.cancelled(incoming.answer, after)
            await asyncio.sleep(0.2)
            self.assertIn(incoming.state, ("EARLY", "INCOMING", "CONFIRMED"))
            await call.hangup()  # answered or still ringing: it ends cleanly
            await self.idle()


class EvidenceTest(unittest.IsolatedAsyncioTestCase):
    """Two-way recording, the report, and the evidence of a call."""

    async def asyncSetUp(self):
        self.phone = AsyncPhone(local("1001", "a", 46000), limits=Limits(max_calls=8))
        await self.phone.__aenter__()
        self.addAsyncCleanup(self.phone.close)
        self.other = await self.phone.account(local("1002", "b", 46200))
        self.folder = Path(tempfile.mkdtemp())

    def channels(self, path):
        """RMS of each channel in 100 ms blocks, and the length in seconds."""
        with wave.open(str(path)) as file:
            count, rate = file.getnchannels(), file.getframerate()
            data = array.array("h", file.readframes(file.getnframes()))
        step = rate // 10
        levels = [
            [rms(side[i : i + step].tobytes()) for i in range(0, len(side), step)]
            for side in (data[c::count] for c in range(count))
        ]
        return levels, len(data) / count / rate

    async def answer_with(self, **media):
        self.other.on(AsyncPhone.Incoming)(lambda e: e.call.answer(**media))

    async def test_recording_both_sides(self):
        path = self.folder / "stereo.wav"
        await self.answer_with()  # the far end is silent
        hiss = save_wav(self.folder / "noise.wav", noise(10))
        async with self.phone.call(self.other.uri) as call:
            await call.send("wav", hiss, loop=True)
            await call.record(path, mix="stereo")  # already sending
            started = time.monotonic()
            await asyncio.sleep(1)
            await call.mute()  # the far end hears nothing, nor does the file
            await asyncio.sleep(1)
            await call.mute(False)
            # a slow machine takes longer; closing the file is not in it
            elapsed = time.monotonic() - started
            await call.record(None)
            mixed = self.folder / "both.wav"
            await call.record(mixed, mix="both")
            await asyncio.sleep(0.7)
            with self.assertRaises(ValueError):
                await call.record(path, mix="left")
        (received, sent), seconds = self.channels(path)
        self.assertAlmostEqual(seconds, elapsed, delta=0.3)
        self.assertLess(max(received), 50)
        self.assertGreater(max(sent[2:8]), 300)
        self.assertLess(max(sent[13:18]), 50)
        (both,), seconds = self.channels(mixed)
        self.assertGreater(seconds, 0.5)  # closed by the hangup
        self.assertGreater(max(both), 300)

    async def test_playing_pauses_and_goes_on_from_the_same_place(self):
        path, part = self.folder / "stereo.wav", self.folder / "part.wav"
        await self.answer_with()  # silent
        hiss = save_wav(self.folder / "second.wav", noise(1))
        async with self.phone.call(self.other.uri) as call:
            with self.assertRaises(FileNotFoundError):
                async with call.playing(self.folder / "none.wav"):
                    pass
            async with call.recording(path, mix="stereo"):
                await asyncio.sleep(0.3)
                async with call.playing(hiss) as sound:  # the block goes on
                    await asyncio.sleep(0.5)
                    sound.pause()
                    await asyncio.sleep(1)  # longer than what is left to play
                    sound.resume()
                    await asyncio.wait_for(sound.wait(), 5)
                await asyncio.sleep(0.3)
            with wave.open(str(path)):  # closed by the block: a whole WAV
                pass
            with self.assertRaises(ZeroDivisionError):
                async with call.recording(part), call.playing(hiss, loop=True):
                    await asyncio.sleep(0.3)
                    1 / 0  # noqa: B018 - an error inside the blocks
            self.assertGreater(self.channels(part)[1], 0.2)
            ref = call.ref
            endpoint = self.phone._endpoint
            left = await self.phone._run(lambda: len(endpoint.calls[ref].plays))
            self.assertEqual(left, 0)
            async with call.playing(hiss, loop=True) as sound:
                await call.hangup()
                await asyncio.wait_for(sound.wait(), 5)  # the call ends a loop
        (_, sent), _ = self.channels(path)
        loud = [level > 300 for level in sent]
        runs = [(on, len(list(run))) for on, run in itertools.groupby(loud)]
        self.assertEqual([on for on, _ in runs], [False, True, False, True, False])
        self.assertGreater(runs[2][1], 6)  # the pause is silence
        # one second in all: from the start again it would be 1.5
        self.assertAlmostEqual(runs[1][1] + runs[3][1], 10, delta=3)

    async def test_playing_starts_at_a_point_and_tells_its_position(self):
        await self.answer_with()  # silent
        hiss = save_wav(self.folder / "two.wav", noise(2))
        async with self.phone.call(self.other.uri) as call:
            for outside in (-0.1, 2.5):
                with self.assertRaises(ValueError):
                    async with call.playing(hiss, start=outside):
                        pass
            started = asyncio.get_running_loop().time()
            async with call.playing(hiss, start=1.5) as sound:
                self.assertAlmostEqual(sound.position(), 1.5, delta=0.15)
                await asyncio.sleep(0.2)
                sound.pause()
                await asyncio.sleep(0.1)  # the pause reaches the engine
                paused_at = sound.position()
                self.assertAlmostEqual(paused_at, 1.7, delta=0.2)
                await asyncio.sleep(0.3)
                self.assertEqual(sound.position(), paused_at)
                sound.resume()
                await asyncio.wait_for(sound.wait(), 5)
            self.assertAlmostEqual(sound.position(), 2, delta=0.1)  # the end
            # half a second of sound and the pause, not the two of the file:
            # from its start that is 2.6 s, and a slow runner took 1.62
            self.assertLess(asyncio.get_running_loop().time() - started, 2.2)
            async with call.playing(hiss, loop=True, start=1.9) as sound:
                await asyncio.sleep(0.4)
                self.assertLess(sound.position(), 1)  # went round

    async def heard(self, call):
        """The loudest level the far end of `call` gets in half a second."""
        levels = []
        for _ in range(5):
            await asyncio.sleep(0.1)
            levels.append((await call.levels())["rx"])
        return max(levels)

    async def test_a_hold_waits_for_the_reinvite_under_way(self):
        self.other.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
        async with self.phone.call(self.other.uri) as call:
            for _ in range(3):
                await call._do(lambda native: native.hold())  # not waited for
                self.assertFalse((await call.unhold()).held)

    async def test_holds_of_both_ends_that_cross(self):
        answered = []

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            answered.append(event.call)
            await event.call.answer()

        async with self.phone.call(self.other.uri) as call:
            await asyncio.sleep(0.2)  # the far end gets the ACK
            far = answered[0]
            events = await asyncio.gather(call.hold(), far.hold())
            self.assertTrue(all(e.held for e in events))
            codes = [m.code for m in call.trace]
            self.assertIn(491, codes)  # they did cross

    async def test_a_call_that_ends_between_two_tries_ends_the_hold(self):
        answered = []

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            answered.append(event.call)
            await event.call.answer()

        async with self.phone.call(self.other.uri) as call:
            await asyncio.sleep(0.2)  # the far end gets the ACK
            far = answered[0]
            near = asyncio.create_task(call.hold())
            crossing = asyncio.create_task(far.hold())
            await until(lambda: 491 in [m.code for m in call.trace])
            await far.hangup()
            with self.assertRaises(CallFailed):
                await asyncio.wait_for(near, 1)
            await asyncio.wait({crossing})
            crossing.exception()

    async def test_a_hold_behind_a_stuck_one_times_out(self):
        self.other.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
        async with self.phone.call(self.other.uri) as call:

            async def busy(*args):  # another re-INVITE never gets its answer
                raise PhoneError("busy", PJError(70013, "PJ_EINVALIDOP", ""))

            with mock.patch.object(call, "_do", busy):
                with self.assertRaises(WaitTimeout):
                    await call.hold(timeout=0.2)

    async def test_the_audio_comes_back_after_both_ends_hold(self):
        answered = []

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            answered.append(event.call)
            await event.call.answer()  # silent

        hiss = save_wav(self.folder / "noise.wav", noise(10))
        async with self.phone.call(self.other.uri) as call:
            await call.send("wav", hiss, loop=True)
            far = answered[0]
            self.assertGreater(await self.heard(far), 0)
            ref, endpoint = call.ref, self.phone._endpoint
            before = await self.phone._run(lambda: len(endpoint.calls[ref].links))
            for round_ in range(6):
                for change in (call.hold, far.hold, call.unhold, far.unhold):
                    await change()
                    await asyncio.sleep(0.2)  # the far end gets the ACK
                self.assertGreater(await self.heard(far), 0, f"round {round_}")
            links = await self.phone._run(lambda: len(endpoint.calls[ref].links))
            self.assertEqual(links, before)  # not two more a hold

    async def test_playing_goes_on_after_a_hold(self):
        answered = []

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            answered.append(event.call)
            await event.call.answer()  # silent

        hiss = save_wav(self.folder / "noise.wav", noise(10))
        async with self.phone.call(self.other.uri) as call:
            async with call.playing(hiss, loop=True) as sound:
                self.assertGreater(await self.heard(answered[0]), 0)
                await call.hold()
                await asyncio.sleep(0.1)  # the hold reaches the sound
                held_at = sound.position()
                await asyncio.sleep(0.5)
                self.assertEqual(sound.position(), held_at)  # it waits
                await call.unhold()
                self.assertGreater(await self.heard(answered[0]), 0)
                self.assertGreater(sound.position(), held_at)

    async def test_recording_from_the_settings_and_the_default(self):
        hiss = save_wav(self.folder / "noise.wav", noise(10))
        await self.answer_with(media="wav", wav=str(hiss))
        stereo, plain = self.folder / "s.wav", self.folder / "p.wav"
        await self.phone.configure(record=str(stereo), record_mix="stereo")
        async with self.phone.call(self.other.uri) as call:
            await call.play(save_wav(self.folder / "beep.wav", tone(1000, 0.5)))
        (received, sent), _ = self.channels(stereo)
        self.assertGreater(max(received), 300)
        self.assertGreater(max(sent), 300)  # play() is sent audio too
        await self.phone.configure(record=str(plain), record_mix="received")
        async with self.phone.call(self.other.uri) as call:
            await call.send("wav", str(hiss), loop=True)
            await asyncio.sleep(0.5)
        self.assertEqual(len(self.channels(plain)[0]), 1)

    async def test_who_ended_the_call_and_why(self):
        ends = []
        self.other.on(Call.Ended)(lambda e: ends.append(e.report))

        async def ended(call):
            report = await call.ended(timeout=5)
            await until(lambda: ends)
            far = ends.pop()
            return (report.ended_by, report.end_reason, far.ended_by, far.end_reason)

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            if behaviour == "reject":
                await event.call.reject(486)
            elif behaviour != "ring":
                await event.call.answer()
                if behaviour == "hangup":
                    await asyncio.sleep(0.3)
                    await event.call.hangup()

        behaviour = "answer"
        async with self.phone.call(self.other.uri) as call:
            pass
        self.assertEqual(await ended(call), ("local", "hangup", "remote", "hangup"))
        self.assertGreaterEqual(call.report.pdd_seconds, 0)
        self.assertLessEqual(call.report.pdd_seconds, call.report.answer_time_seconds)
        behaviour = "hangup"
        call = await self.phone.dial(self.other.uri)
        self.assertEqual(await ended(call), ("remote", "hangup", "local", "hangup"))
        behaviour = "reject"
        call = await self.phone.dial(self.other.uri)
        self.assertEqual(await ended(call), ("remote", "rejected", "local", "rejected"))
        behaviour = "ring"
        call = await self.phone.dial(self.other.uri)
        await call.wait_for(Call.StateChanged, lambda e: e.state == "EARLY")
        await call.hangup()
        self.assertEqual(
            await ended(call), ("local", "cancelled", "remote", "cancelled")
        )

    async def test_nobody_answers_is_the_network(self):
        await self.phone.close()
        silent = SlowPeer()
        self.addCleanup(silent.sock.close)
        settings = replace(local("1001", "a", 46000), sip_timeout_ms=1000)
        async with AsyncPhone(settings) as phone:
            report = await (await phone.dial(silent.uri)).ended(timeout=8)
            self.assertEqual(
                (report.ended_by, report.end_reason), ("network", "timeout")
            )
            self.assertIsNone(report.pdd_seconds)

    async def test_the_cause_the_far_end_gives(self):
        peer = SlowPeer()
        self.addCleanup(peer.sock.close)
        call = await self.phone.dial(peer.uri)
        peer.answer(await peer.receive(), 486, "Reason: Q.850;cause=17")
        report = await call.ended(timeout=5)
        self.assertEqual((report.ended_by, report.end_reason), ("remote", "rejected"))
        self.assertEqual(report.end_cause, "Q.850;cause=17")

    async def test_report_metrics_and_json(self):
        await self.answer_with(media="echo")
        async with self.phone.call(self.other.uri) as call:
            await call.wait_for(Call.Stats, lambda e: e.stats.rx_packets >= 20)
        metrics = call.report.stats.metrics
        self.assertEqual(metrics["rx_loss_percent"].source, "local")
        self.assertEqual(metrics["rx_loss_percent"].value, 0)
        self.assertEqual(metrics["tx_lost"].source, "remote")
        data = json.loads(call.report.to_json())
        self.assertEqual(
            (data["ended_by"], data["end_reason"], data["codec"]),
            ("local", "hangup", "PCMA"),
        )
        self.assertEqual(data["metrics"]["rx_packets"]["unit"], "packets")
        self.assertEqual(data["raw"]["call_id"], call.call_id)
        # no RTP and no RTCP from the far end: no sample, not a zero
        raw = copy.deepcopy(call.report.stats.raw)
        raw["rx"] |= {"packets": 0, "lost_packets": 0, "jitter_ms": None}
        raw["tx"] |= {"rtcp_updates": 0, "lost_packets": 0}
        raw |= {"rtt_ms": None, "mos_estimated": None}
        empty = Stats.parse([raw]).metrics
        missing = {name for name, metric in empty.items() if metric.value is None}
        self.assertEqual(set(empty) - missing, {"rx_packets", "tx_packets"})

    async def test_trace_is_saved_without_secrets(self):
        await self.phone.close()
        settings = replace(local("1001", "a", 46000), ice=True)
        async with AsyncPhone(settings) as phone:
            other = await phone.account(user="1002")
            other.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
            async with phone.call(other.uri) as call:
                pass
        key = re.search(r"a=ice-pwd:(\S+)", call.trace[0].raw)[1]
        text = call.trace.save(self.folder / "call.txt").read_text()
        self.assertIn("INVITE (SDP)", text.splitlines()[0])
        self.assertNotIn(key, text)
        self.assertIn(key, call.trace.text(redact_secrets=False))
        packets, notes = read_pcapng(call.trace.save(self.folder / "call.pcapng"))
        self.assertIn(b"not captured on the wire", notes)
        self.assertEqual(len(packets), len(call.trace))
        self.assertNotIn(key.encode(), b"".join(p[4] for p in packets))
        source, sport, target, dport, payload = packets[0]
        self.assertEqual((sport, dport), (5090, 5091))
        self.assertTrue(payload.startswith(b"INVITE "))
        body = payload.split(b"\r\n\r\n", 1)[1]
        length = re.search(rb"Content-Length:\s*(\d+)", payload)[1]
        self.assertEqual(int(length), len(body))  # it follows what was removed

    async def test_presence_goes_to_the_server_with_publish(self):
        server = SlowPeer()
        self.addCleanup(server.sock.close)
        got, refuse = [], False

        def refused(text):
            if text.startswith("PUBLISH"):
                got.append(text)
                return refuse
            return False

        server.serve(refused)
        port = server.sock.getsockname()[1]
        account = await self.phone.account(
            replace(
                local("1003", "c", 46400),
                server="127.0.0.1",
                port=port,
                proxy=f"sip:127.0.0.1:{port};lr",
                register=True,
                publish=True,
            )
        )
        failed = collect(account, AsyncPhone.PublishFailed)
        await account.set_presence(True, "here", activity="busy")
        await until(lambda: got)
        self.assertIn("Event: presence", got[0])
        self.assertIn("<basic>open</basic>", got[0])
        self.assertIn("busy", got[0])

        # Out and in again: the server forgets it, then gets it back.
        await account.unregister()
        await until(lambda: "Expires: 0" in got[-1])
        self.assertIn("SIP-If-Match: tag1", got[-1])
        count = len(got)
        await account.register()
        await until(lambda: len(got) > count)
        self.assertIn("<basic>open</basic>", got[-1])
        self.assertIn("busy", got[-1])
        self.assertEqual(failed, [])

        refuse = True  # said once, and the account goes on
        await account.set_presence(False)
        await until(lambda: failed)
        self.assertEqual((failed[0].code, failed[0].account_id), (489, "c"))
        count = len(got)
        await account.set_presence(True)
        await account.register()
        await until(lambda: len(got) > count)
        await asyncio.sleep(0.3)
        self.assertEqual(len(failed), 1)
        self.assertTrue(account.registered)
        refuse = False  # it works again: a new refusal is told again
        count = len(got)
        await account.register()
        await until(lambda: len(got) > count)
        await asyncio.sleep(0.3)
        refuse = True
        await account.set_presence(False)
        await until(lambda: len(failed) == 2)

    async def test_offline_goes_to_the_server_after_each_register(self):
        server = SlowPeer()
        self.addCleanup(server.sock.close)
        got = []

        def keep(text):
            if text.startswith("PUBLISH"):
                got.append(text)
            return False

        server.serve(keep)
        account = await self.phone.account(publisher(server, "1003", "c", 46400))
        await account.set_presence(False, "in a meeting")
        for _ in range(2):
            await until(lambda: got and "<basic>closed</basic>" in got[-1])
            self.assertIn("in a meeting", got[-1])
            await account.unregister()
            await until(lambda: "Expires: 0" in got[-1])
            await account.register()
        await until(lambda: "<basic>closed</basic>" in got[-1])

    async def test_publish_failed_reaches_the_account_with_the_same_address(self):
        server, refused, got = SlowPeer(), set(), []
        self.addCleanup(server.sock.close)

        def refuse(text):
            if not text.startswith("PUBLISH"):
                return False
            note = re.search(r"note>(\w+)<", text)  # none in the last one
            got.append(note and note[1])
            return got[-1] in refused

        server.serve(refuse)
        accounts, failed = {}, {}
        for account_id, rtp_port in (("c", 46400), ("d", 46600)):
            account = await self.phone.account(
                publisher(server, "1003", account_id, rtp_port)
            )
            accounts[account_id] = account
            failed[account_id] = collect(account, AsyncPhone.PublishFailed)
            await account.set_presence(True, account_id)
            await until(lambda: account_id in got)  # noqa: B023
        await asyncio.sleep(0.2)
        for count in (1, 2):
            refused.add("d")
            for account_id, account in accounts.items():
                await account.set_presence(True, account_id)
            await until(lambda: len(failed["d"]) == count)  # noqa: B023
            await accounts["d"].register()  # refused again: said once
            await asyncio.sleep(0.3)
            self.assertEqual((len(failed["c"]), len(failed["d"])), (0, count))
            refused.clear()
            await accounts["d"].register()  # it works again
            await asyncio.sleep(0.3)
        self.assertEqual((failed["d"][0].code, failed["d"][0].account_id), (489, "d"))

    async def test_publish_failed_comes_again_beside_accounts_with_no_presence(self):
        server, refusing, got = SlowPeer(), [False], []
        self.addCleanup(server.sock.close)

        def refuse(text):
            if text.startswith("PUBLISH"):
                got.append(text)
            return text.startswith("PUBLISH") and refusing[0]

        server.serve(refuse)
        for account_id, rtp_port in (("c", 46400), ("d", 46600)):
            await self.phone.account(publisher(server, "1003", account_id, rtp_port))
        account = await self.phone.account(publisher(server, "1004", "e", 46800))
        failed = collect(account, AsyncPhone.PublishFailed)
        for count in (1, 2):
            sent = len(got)
            await account.register()
            await account.set_presence(True)
            await until(lambda: len(got) > sent)  # noqa: B023
            await asyncio.sleep(0.2)
            refusing[0] = True
            await account.set_presence(True, "back")
            await until(lambda: len(failed) == count)  # noqa: B023
            refusing[0] = False

    async def test_a_closed_account_leaves_no_presence_on_the_server(self):
        server, refusing, got = SlowPeer(), [False], []
        self.addCleanup(server.sock.close)

        def refuse(text):
            if text.startswith("PUBLISH"):
                got.append(text)
            return text.startswith("REGISTER") and refusing[0]

        server.serve(refuse)
        account = await self.phone.account(publisher(server, "1003", "c", 46400))
        await account.set_presence(True)
        await until(lambda: got)
        await asyncio.sleep(0.2)
        refusing[0] = True
        with contextlib.suppress(RegistrationFailed):  # it may return before
            await account.register()
        await until(lambda: not account.registered)
        await account.close()
        self.assertEqual(sum("Expires: 0" in text for text in got), 1)

    async def test_each_call_offers_its_own_codec(self):
        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            await event.call.answer(media="echo")

        await self.other.configure(codec="PCMA,PCMU,G722")
        async with (
            self.phone.call(self.other.uri, codec="PCMU") as one,
            self.phone.call(self.other.uri, codec="G722,PCMA") as two,
        ):
            await asyncio.gather(one.hold(), two.hold())  # the re-INVITE too
            await asyncio.gather(one.unhold(), two.unhold())
        for call, payloads in ((one, ["0"]), (two, ["9", "8"])):
            offers = [
                m.raw
                for m in call.trace
                if m.direction == "TX" and m.method == "INVITE" and "m=audio" in m.raw
            ]
            self.assertEqual(len(offers), 3)
            for offer in offers:
                media = re.search(r"m=audio \d+ \S+ (.*)", offer)[1].split()
                self.assertEqual([p for p in media if int(p) < 96], payloads)
        self.assertEqual(one.report.stats.codec, "PCMU")
        self.assertEqual(two.report.stats.codec, "G722")

        call = await self.phone.dial(self.other.uri)  # the account's setting
        await call.answered()
        await call.hangup()
        self.assertEqual(call.report.stats.codec, "PCMA")

        events = []
        self.other.on(AsyncPhone.Incoming)(events.append)
        with self.assertRaisesRegex(ValueError, "NOPE"):
            await self.phone.dial(self.other.uri, codec="NOPE")
        await asyncio.sleep(0.2)
        self.assertEqual(events, [])  # no INVITE went out

    async def test_the_rtp_of_a_call_goes_in_the_capture(self):
        answered = []

        @self.other.on(AsyncPhone.Incoming)
        async def answer(event):
            answered.append(event.call)
            await event.call.answer(media="echo")

        await self.phone.configure(capture_rtp=True)
        async with self.phone.call(self.other.uri) as call:
            await asyncio.sleep(1.5)
            live = len(call.rtp)
            self.assertGreater(live, 20)  # it comes during the call
        self.assertGreater(len(call.rtp), live)  # and the rest at its end
        self.assertEqual(answered[0].rtp, [])  # that account did not ask for it

        stream = call.report.raw["streams"][-1]
        audio = [p for p in call.rtp if p.kind == "RTP"]
        self.assertTrue(all(p.data[0] >> 6 == 2 for p in call.rtp))  # RTP version
        for direction, counter in (("TX", "tx"), ("RX", "rx")):
            packets = [p for p in audio if p.direction == direction]
            self.assertAlmostEqual(
                len(packets), stream[counter]["packets"], delta=3, msg=direction
            )
            ours, theirs = stream["local_rtp"], stream["source_rtp"]
            ends = (ours, theirs) if direction == "TX" else (theirs, ours)
            self.assertEqual({(p.source, p.target) for p in packets}, {ends})
            numbers = [int.from_bytes(p.data[2:4]) for p in packets]
            steps = {(b - a) % 65536 for a, b in itertools.pairwise(numbers)}
            self.assertEqual(steps, {1})  # none missing, in order
        self.assertTrue(any(p.kind == "RTCP" for p in call.rtp))

        path = self.folder / "all.pcapng"
        packets, _ = read_pcapng(call.trace.save(path, rtp=call.rtp))
        self.assertEqual(len(packets), len(call.trace) + len(call.rtp))
        self.assertTrue(packets[0][4].startswith(b"INVITE "))
        self.assertIn(audio[0].data, [p[4] for p in packets])
        with self.assertRaises(ValueError):
            call.trace.save(self.folder / "all.txt", rtp=call.rtp)

    async def carried(self, **options):
        """The call, after a hold, and the sizes of the RTP packets that one
        end copied as sent and the other as received."""
        await self.phone.close()
        settings = replace(local("1001", "a", 46000), capture_rtp=True, **options)
        async with AsyncPhone(settings) as phone:
            other = await phone.account(user="1002", **options)
            calls = []

            @other.on(AsyncPhone.Incoming)
            async def answer(event):
                calls.append(event.call)
                await event.call.answer(media="echo")

            async with phone.call(other.uri) as call:
                await call.hold()
                await call.unhold()
                await asyncio.sleep(1.2)
        sent = {p.data for p in call.rtp if (p.kind, p.direction) == ("RTP", "TX")}
        got = {p.data for p in calls[0].rtp if p.direction == "RX"}
        self.assertGreater(len(got & sent), 40)  # the same bytes
        self.assertEqual({p.direction for p in call.rtp}, {"TX", "RX"})
        ends = {end for p in call.rtp for end in (p.source, p.target)}
        self.assertNotIn("", ends)
        path = call.trace.save(self.folder / "carried.pcapng", rtp=call.rtp)
        self.assertEqual(len(read_pcapng(path)[0]), len(call.trace) + len(call.rtp))
        return call, {len(data) for data in sent}

    async def test_the_rtp_capture_with_ice(self):
        _, sizes = await self.carried(ice=True)
        self.assertEqual(sizes, {12 + 160})

    async def test_the_rtp_capture_with_rtcp_on_the_same_port(self):
        call, sizes = await self.carried(rtcp_mux=True)
        self.assertEqual(sizes, {12 + 160})
        for packet in call.rtp:
            is_rtcp = 200 <= packet.data[1] <= 207
            self.assertEqual(packet.kind, "RTCP" if is_rtcp else "RTP")
            ours = packet.source if packet.direction == "TX" else packet.target
            self.assertTrue(ours.endswith(":46000"), packet)
        rtcp = {p.direction for p in call.rtp if p.kind == "RTCP"}
        self.assertEqual(rtcp, {"TX", "RX"})

    async def tls(self):
        """Settings of an account over TLS, with a certificate of its own."""
        if not (await self.phone.capabilities()).tls:
            self.skipTest("this build has no TLS")
        key, cert = self.folder / "key.pem", self.folder / "cert.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
             "-subj", "/CN=127.0.0.1", "-keyout", key, "-out", cert],
            check=True, capture_output=True,
        )  # fmt: skip
        return {
            "transport": "tls",
            "tls_verify": False,
            "tls_cert_file": str(cert),
            "tls_key_file": str(key),
            "srtp": "mandatory",
        }

    async def dial_the_server(self, **settings):
        """A number and a message, to a server on a port of its own."""
        server = await self.phone.account(
            replace(local("600", "s", 46400, port=5094), **settings)
        )
        account = await self.phone.account(
            replace(local("1003", "c", 46600, port=5095), **settings), port=5094
        )
        texts = collect(server, AsyncPhone.Message)

        @server.on(AsyncPhone.Incoming)
        async def answer(event):
            await event.call.answer(media="echo")

        async with account.call("600") as call:
            self.assertNotIn("\r\nRoute:", call.trace[0].raw)  # PJSIP's own hint
        self.assertEqual((await account.message("600", "hello")).code, 200)
        await until(lambda: texts)

    async def test_a_number_goes_to_the_port_of_the_server(self):
        await self.dial_the_server()

    @unittest.skipIf(sys.platform == "win32", "Schannel takes no certificate file")
    @unittest.skipUnless(shutil.which("openssl"), "makes the certificate")
    async def test_a_number_goes_over_the_tls_of_the_account(self):
        await self.dial_the_server(**await self.tls())

    async def test_a_redirected_call_leaves_the_server_for_another_one(self):
        server, there = SlowPeer(), SlowPeer()
        self.addCleanup(server.sock.close)
        self.addCleanup(there.sock.close)
        port = server.sock.getsockname()[1]
        settings = replace(local("1003", "c", 46400), port=port, follow_redirects=True)
        account = await self.phone.account(settings)
        dialing = asyncio.create_task(account.dial("600"))
        server.answer(await server.receive(), 302, f"Contact: <{there.uri}>")
        invite = await there.receive()
        self.assertTrue(invite[0][0].startswith(f"INVITE {there.uri}"), invite[0][0])
        there.answer(invite, 486)
        call = await dialing
        self.assertEqual((await call.ended()).code, 486)
        told = [e.target for e in call.timeline if isinstance(e, Call.Redirected)]
        self.assertEqual(told, [f"<{there.uri}>"])

    async def test_a_subscription_to_another_server_is_renewed_there(self):
        server, there = SlowPeer(), SlowPeer()
        self.addCleanup(server.sock.close)
        self.addCleanup(there.sock.close)
        port = server.sock.getsockname()[1]
        settings = replace(local("1003", "c", 46400), port=port)
        account = await self.phone.account(settings)

        async def ended(event, why):
            """The first subscription, that `there` accepts and ends."""
            await account.subscribe(there.uri, dialog=event == "dialog")
            lines, address = await there.receive()
            lines = [f"{x};tag=far" if x.startswith("To:") else x for x in lines]
            headers = "Expires: 300", f"Contact: <{there.uri}>"
            there.answer((lines, address), 200, *headers)
            named = dict(x.split(": ", 1) for x in lines[1:] if ": " in x)
            there.send(
                "NOTIFY",
                named["Contact"].strip("<>"),
                address,
                f"From: {named['To']}",
                f"To: {named['From']}",
                f"Call-ID: {named['Call-ID']}",
                f"Event: {event}",
                f"Subscription-State: terminated;reason={why}",
            )
            return address

        async def renewed():
            lines, _ = await there.receive()
            self.assertTrue(lines[0].startswith(f"SUBSCRIBE {there.uri}"), lines[0])

        for event in ("presence", "dialog"):
            with self.subTest(event=event):
                await ended(event, "timeout")
                await renewed()  # PJSUA says 0.5 s
                await account.unsubscribe(there.uri)
        # It subscribes to us: PJSUA does the same at once
        address = await ended("presence", "probation;retry-after=60")
        await asyncio.sleep(0.2)  # the NOTIFY is in
        there.send(
            "SUBSCRIBE",
            account.uri,
            address,
            f'From: "sip:201@pbx.local" <{there.uri}>;tag=new',
            f"To: <{account.uri}>",
            "Call-ID: from-there",
            "Event: presence",
            "Expires: 300",
        )
        while True:  # our NOTIFY comes too
            lines, _ = await there.receive()
            if lines[0].startswith("SUBSCRIBE"):
                break
        server.sock.settimeout(0.7)  # past the time of PJSUA's own renewal
        with self.assertRaises(TimeoutError):
            server.sock.recvfrom(65535)

    async def test_a_name_that_looks_like_the_log_ends_no_subscription(self):
        server, there = SlowPeer(), SlowPeer()
        self.addCleanup(server.sock.close)
        self.addCleanup(there.sock.close)
        port = server.sock.getsockname()[1]
        settings = replace(local("1003", "c", 46400), port=port)
        account = await self.phone.account(settings)
        await account.subscribe(there.uri)
        lines, address = await there.receive()
        lines = [f"{x};tag=far" if x.startswith("To:") else x for x in lines]
        headers = "Expires: 300", f"Contact: <{there.uri}>"
        there.answer((lines, address), 200, *headers)
        ended = collect(account, Call.Ended)
        for method in ("INVITE", "CANCEL"):
            there.send(
                method,
                account.uri,
                address,
                f'From: "Resubscribing buddy id 0 in 600000 ms" <{there.uri}>;tag=x',
                f"To: <{account.uri}>",
                "Call-ID: forged",
                branch="z9hG4bKforged",
            )
            await asyncio.sleep(0.3)
        await until(lambda: ended)
        there.sock.settimeout(0.7)
        with self.assertRaises(TimeoutError):
            while True:
                data = there.sock.recv(65535).decode()
                self.assertFalse(data.startswith("SUBSCRIBE"), data)

    async def test_an_account_takes_no_route_from_the_one_closed_before(self):
        far = SlowPeer()  # another host and port: straight there
        self.addCleanup(far.sock.close)
        for _ in range(3):
            account = await self.phone.account(local("1003", "c", 46400, port=5095))
            core = self.phone._hub.engine.endpoint  # both in one turn of the engine

            def leave():
                core.send_typing(far.uri, account_id="c")  # noqa: B023
                core.close_account("c")  # noqa: B023
                return list(core.off_route)  # noqa: B023

            self.assertEqual(await self.phone._run(leave), [])
            await account.close()
        await self.dial_the_server()

    async def test_the_subscriptions_go_to_the_port_of_the_server(self):
        server, got = SlowPeer(), []
        self.addCleanup(server.sock.close)

        def keep(text):
            got.append(text.split()[0])
            return False

        server.serve(keep)
        port = server.sock.getsockname()[1]
        account = await self.phone.account(
            replace(local("1003", "c", 46400), mwi=True, publish=True, port=port)
        )
        await account.register()
        await account.set_presence(True)
        await until(lambda: {"REGISTER", "PUBLISH", "SUBSCRIBE"} <= set(got))

    @unittest.skipIf(sys.platform == "win32", "Schannel takes no certificate file")
    @unittest.skipUnless(shutil.which("openssl"), "makes the certificate")
    async def test_the_rtp_capture_with_srtp_is_decrypted(self):
        call, sizes = await self.carried(**await self.tls())
        self.assertIn("RTP/SAVP", call.trace[0].raw)
        self.assertEqual(sizes, {12 + 160})  # without SRTP's authentication tag

    def test_redact(self):
        head = (
            "REGISTER sip:pbx SIP/2.0\r\n"
            'Authorization: Digest username="1001", nonce="n", response="dead", '
            'cnonce="beef"\r\n'
            "Proxy-Authorization: Basic MTAwMTpzZWNyZXQ=\r\n"
            "Contact: <sip:1001:hunter2@10.0.0.9:5070>\r\n\r\n"
        )
        clean = simple_phone.redact(head)
        for secret in ("dead", "beef", "MTAwMTpzZWNyZXQ=", "hunter2"):
            self.assertNotIn(secret, clean)
        for kept in ('username="1001"', 'nonce="n"', "sip:1001:", "@10.0.0.9:5070"):
            self.assertIn(kept, clean)


def read_pcapng(path):
    """([(source, port, target, port, payload)], bytes of the header block)."""
    data, at, packets, notes = path.read_bytes(), 0, [], b""
    while at < len(data):
        kind, size = struct.unpack_from("<II", data, at)
        assert struct.unpack_from("<I", data, at + size - 4)[0] == size
        if kind == 0x0A0D0D0A:
            notes = data[at : at + size]
        elif kind == 6:
            length = struct.unpack_from("<I", data, at + 20)[0]
            packet = data[at + 28 : at + 28 + length]
            assert packet[0] == 0x45 and sum_16(packet[:20]) == 0xFFFF
            sport, dport, udp, _ = struct.unpack_from("!HHHH", packet, 20)
            pseudo = packet[12:20] + struct.pack("!HH", 17, udp)
            assert sum_16(pseudo + packet[20:]) == 0xFFFF  # checksums hold
            packets.append((packet[12:16], sport, packet[16:20], dport, packet[28:]))
        at += size
    return packets, notes


def sum_16(data):
    data += b"\0" * (len(data) % 2)
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return total


class RoundTripTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_stream_before_the_answer_leaves_nothing(self):
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            other = await phone.account(local("1002", "b", 46200))
            call = await phone.dial(other.uri)
            with self.assertRaises(PhoneError):
                await call.stream()
            left = await call._do(lambda core: len(core.streams_out))
            self.assertEqual(left, 0)

    async def test_the_round_trip_of_the_audio(self):
        async with AsyncPhone(local("1001", "a", 46000)) as phone:
            echo = await phone.account(replace(local("1002", "b", 46200), media="echo"))
            mute = await phone.account(local("1003", "c", 46400))
            for account in (echo, mute):
                account.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
            async with phone.call(echo.uri) as call:
                delays = [await call.round_trip() for _ in range(3)]
                for delay in delays:  # two jitter buffers, at least a frame each
                    self.assertTrue(40 <= delay < 1000, delays)
                self.assertFalse(call._audio_queues)

                stream = await call.stream()  # other audio, during the measure

                async def talk():
                    for _ in range(100):
                        stream.write(tone(300, 0.02, volume=2000))
                        await asyncio.sleep(0.02)

                stream.write(tone(300, 0.3, volume=2000))  # stays 0.3 s ahead
                talking = asyncio.create_task(talk())
                delays += [await call.round_trip()]
                delays += await asyncio.gather(call.round_trip(), call.round_trip())
                # The jitter buffers move it by some frames, other audio or not. An
                # echo taken for another is off by a tone (0.2 s) or more.
                self.assertLess(max(delays) - min(delays), 200, delays)
                await talking
                for wait in (0, 0.001, 0.05):  # cancelled: nothing stays behind
                    task = asyncio.create_task(call.round_trip())
                    await asyncio.sleep(wait)
                    task.cancel()
                    await asyncio.wait({task})
                self.assertFalse(call._audio_queues)
                for _ in range(50):  # the engine undoes a cancelled one later
                    left = await call._do(lambda c: (len(c.taps), len(c.streams_out)))
                    if left == (0, 1):
                        break
                    await asyncio.sleep(0.1)
                self.assertEqual(left, (0, 1))  # the stream of the talk
            with self.assertRaises(CallEnded):
                await call.round_trip()
            async with phone.call(mute.uri) as call:
                with self.assertRaisesRegex(WaitTimeout, "echo of the tone"):
                    await call.round_trip(timeout=0.5)
                task = asyncio.create_task(call.round_trip(timeout=5))
                await asyncio.sleep(0.3)
                await call.hangup()
                with self.assertRaises(CallEnded):
                    await task


class SyncPhoneTest(unittest.TestCase):
    def test_same_api_without_await(self):
        with Phone(local("1001", "a", 46000), limits=Limits(max_calls=4)) as phone:
            other = phone.account(local("1002", "b", 46200))

            @other.on(AsyncPhone.Incoming)
            async def answer(event):
                await event.call.answer(media="echo")

            with phone.call(other.uri) as call:
                call.dtmf("1")
                event = call.wait_for(Call.Stats, lambda e: e.stats.rx_packets >= 10)
                self.assertGreaterEqual(event.stats.rx_packets, 10)
            self.assertTrue(call.report.answered)


class SipSettingsTest(unittest.IsolatedAsyncioTestCase):
    async def invite_head(self, talk=None, **settings):
        """The INVITE the phone sends, as text, with these settings. `talk`
        runs during the call; then every INVITE sent is returned, in a list."""
        async with AsyncPhone(replace(local("1001", "a", 46000), **settings)) as phone:
            other = await phone.account(user="1002")

            @other.on(AsyncPhone.Incoming)
            async def answer(event):
                await event.call.answer()

            async with phone.call(other.uri) as call:
                if talk:
                    await talk(call)
        invites = [
            m.raw.replace("\r\n", "\n")
            for m in call.trace
            if m.direction == "TX" and m.method == "INVITE"
        ]
        self.assertEqual(call.state, "DISCONNECTED")
        return invites if talk else invites[0]

    async def test_compact_form_is_sent_only_when_asked(self):
        compact = await self.invite_head(compact_headers=True)
        self.assertIn("\ni: ", compact)
        self.assertNotIn("\nCall-ID:", compact)
        full = await self.invite_head()  # the setting does not leak to the next phone
        self.assertIn("\nCall-ID:", full)

    async def test_user_agent_header(self):
        self.assertIn(
            "\nUser-Agent: trunk-test/1.0\n",
            await self.invite_head(user_agent="trunk-test/1.0"),
        )
        self.assertNotIn("User-Agent", await self.invite_head())  # PJSUA2 sends none

    async def test_display_name_session_expires_and_rtcp_mux(self):
        invite = await self.invite_head(
            display_name='Ana "QA"',
            session_timer="always",
            session_expires=600,
            rtcp_mux=True,
            qos=True,  # DSCP marks only: the call works the same
        )
        self.assertIn('\nFrom: "Ana \\"QA\\"" <sip:1001@127.0.0.1>', invite)
        self.assertRegex(invite, r"\nSession-Expires: 600\b")
        self.assertIn("\na=rtcp-mux", invite)

    async def test_rfc2543_hold_sends_a_null_address(self):
        async def hold(call):
            await call.hold()

        _, reinvite = await self.invite_head(hold, hold_type="rfc2543")
        self.assertIn("\nc=IN IP4 0.0.0.0", reinvite)

    async def test_register_settings(self):
        registrar = SlowPeer()
        self.addCleanup(registrar.sock.close)
        settings = replace(
            local("1001", "a", 46000),
            port=int(registrar.uri.rsplit(":", 1)[1]),
            register=True,
            register_expires=60,
            register_retry=0,
            register_headers=("X-Test: yes",),
            keepalive=0,
            contact_rewrite=False,
            via_rewrite=False,
        )
        entering = asyncio.ensure_future(AsyncPhone(settings).__aenter__())
        request = await registrar.receive()
        registrar.answer(request, 403)
        with self.assertRaises(RegistrationFailed) as refused:
            await entering
        self.assertIsInstance(refused.exception, AuthFailed)  # 403: credentials
        self.assertEqual(
            (refused.exception.kind, refused.exception.code), ("auth", 403)
        )
        lines = request[0]
        self.assertEqual(lines[0].split()[0], "REGISTER")
        self.assertIn("Expires: 60", lines)
        self.assertIn("X-Test: yes", lines)

    async def test_sip_timers_shorten_the_timeout(self):
        silent = SlowPeer()  # never answers
        self.addCleanup(silent.sock.close)
        fast = replace(local("1001", "a", 46000), sip_t1_ms=100, sip_timeout_ms=1000)
        async with AsyncPhone(fast) as phone:
            start = time.monotonic()
            response = await phone.options(silent.uri)
        self.assertEqual(response.code, 408)
        self.assertLess(time.monotonic() - start, 3)  # 32 s with the defaults

    async def test_ptime_simulated_loss_and_rtcp_xr(self):
        async def talk(call):
            # XR rides on an RTCP report after a random 5 to 13 s: the first
            # one comes 10 to 25 s in. Wait for both ends' reports.
            for _ in range(45):
                await asyncio.sleep(1)
                streams = (await call._do(Native.report))["streams"]
                if streams and streams[-1]["xr"] and streams[-1]["peer_xr"]:
                    break
            self.report = call

        await self.invite_head(
            talk, ptime=30, tx_drop_pct=30, rtcp_xr=True, jb_init_ms=60, jb_max_ms=300
        )
        stream = self.report.report.raw["streams"][-1]
        self.assertEqual(stream["ptime_ms"], 30)
        self.assertGreater(stream["rx"]["lost_packets"], 0)  # the far end drops 30% too
        self.assertIsNotNone(stream["xr"])
        self.assertIsNotNone(stream["peer_xr"])
        self.assertGreater(stream["xr"]["loss_pct"], 0)


if __name__ == "__main__":
    unittest.main()
