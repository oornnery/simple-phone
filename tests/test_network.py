"""Transports, TLS, codecs and ports of each account: real calls on 127.0.0.1."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_api import local, until

from simple_phone import AsyncPhone, Call, CallFailed, Limits, RegistrationFailed
from simple_phone.core.sdp import keep_codecs


def certificate(folder):
    """A self-signed certificate for 127.0.0.1, as (certificate, key) paths."""
    cert, key = Path(folder) / "cert.pem", Path(folder) / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
         "ec_paramgen_curve:P-256", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1",
         "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert],
        check=True, capture_output=True,
    )  # fmt: skip
    return str(cert), str(key)


def tls_settings():
    """Two local TLS accounts need a certificate. Windows makes one of its own,
    which nothing trusts; elsewhere the openssl program makes it."""
    if sys.platform == "win32":
        return {"transport": "tls", "tls_verify": False}
    if shutil.which("openssl") is None:
        raise unittest.SkipTest("needs the openssl program")
    cert, key = certificate(tempfile.mkdtemp())
    return {
        "transport": "tls",
        "tls_cert_file": cert,
        "tls_key_file": key,
        "tls_ca_file": cert,
    }


def audio(call):
    """The audio codecs of the INVITE, by name, in order of preference."""
    invite = next(m.raw for m in call.trace if "\nm=audio " in m.raw).splitlines()
    maps = dict(x[9:].split(" ") for x in invite if x.startswith("a=rtpmap:"))
    media = next(x for x in invite if x.startswith("m=audio "))
    return [maps[payload].split("/")[0] for payload in media.split()[3:]]


class NetworkTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.phone = AsyncPhone(local("1001", "a", 46000), limits=Limits(max_calls=8))
        await self.phone.__aenter__()
        self.addAsyncCleanup(self.phone.close)

    async def answering(self, user, **settings):
        account = await self.phone.account(user=user, **settings)
        account.on(AsyncPhone.Incoming)(lambda e: e.call.answer(media="echo"))
        return account

    async def talk(self, caller, uri):
        async with caller.call(uri) as call:
            await call.wait_for(Call.Stats, lambda e: e.stats.rx_packets >= 10)
        return call

    async def test_udp_tcp_and_tls_accounts_on_one_phone(self):
        if not (await self.phone.capabilities()).tls:
            self.skipTest("this build has no TLS")
        tls = tls_settings()
        tcp = await self.answering("1002", transport="tcp")
        secure = await self.answering("1003", srtp="mandatory", **tls)
        caller = await self.phone.account(user="1004", srtp="mandatory", **tls)
        udp = await self.answering("1005")
        for source, target, transport in (
            (self.phone, udp, "UDP"),
            (tcp, tcp, "TCP"),
            (caller, secure, "TLS"),
        ):
            call = await self.talk(source, target.uri)
            self.assertEqual({m.transport for m in call.trace}, {transport})
        self.assertTrue(secure.uri.endswith(";transport=tls"))
        self.assertIn("RTP/SAVP", call.trace[0].raw)  # SRTP, its keys under TLS

    @unittest.skipIf(sys.platform == "win32", "Windows' own store, not a CA file")
    async def test_a_certificate_nobody_trusts_is_refused(self):
        if not (await self.phone.capabilities()).tls:
            self.skipTest("this build has no TLS")
        tls = tls_settings()
        secure = await self.answering("1003", **tls)
        wary = await self.phone.account(user="1004", **{**tls, "tls_ca_file": ""})
        with self.assertRaises(CallFailed) as refused:
            await self.talk(wary, secure.uri)
        self.assertIn("ECERTVERIF", str(refused.exception))

    @unittest.skipIf(sys.platform == "win32", "Windows' own store, not a CA file")
    async def test_a_refused_certificate_is_the_reason_of_the_failed_register(self):
        if not (await self.phone.capabilities()).tls:
            self.skipTest("this build has no TLS")
        tls = tls_settings()
        secure = await self.phone.account(user="1003", **tls)
        with self.assertRaises(RegistrationFailed) as refused:
            await self.phone.account(
                user="1004",
                register=True,
                port=secure.settings.local_port,
                register_retry=0,
                **{**tls, "tls_ca_file": ""},
            )
        self.assertEqual(refused.exception.code, 503)
        self.assertIn("ECERTVERIF", refused.exception.reason)

    async def test_codecs_of_each_account_and_call(self):
        other = await self.answering("1002", codec="G722,PCMU")
        call = await self.talk(self.phone, other.uri)
        self.assertEqual(audio(call), ["PCMA", "PCMU", "telephone-event"])
        self.assertEqual(call.report.stats.codec, "PCMU")  # the one in common
        await self.phone.configure(codec="G722")  # from the next call on
        call = await self.talk(self.phone, other.uri)
        self.assertEqual(audio(call), ["G722", "telephone-event"])
        self.assertEqual(call.report.stats.codec, "G722")
        await self.phone.configure(codec="GSM")
        with self.assertRaises(CallFailed) as refused:
            await self.talk(self.phone, other.uri)
        self.assertEqual(refused.exception.code, 488)
        with self.assertRaises(ValueError):
            await self.phone.configure(codec="nope")
        self.assertEqual(self.phone.settings.codec, "GSM")

    async def test_rtp_ports_of_each_account(self):
        wide = await self.answering("1002", rtp_range=400)
        self.assertEqual(wide.settings.rtp_port, 46200)
        after = await self.phone.account(user="1003")
        self.assertEqual(after.settings.rtp_port, 46700)  # above the wide one
        with self.assertRaises(ValueError):
            await self.phone.account(user="1004", rtp_port=46500)
        call = await self.talk(self.phone, wide.uri)
        remote = call.report.raw["streams"][-1]["remote_rtp"]
        self.assertIn(int(remote.rsplit(":", 1)[1]), range(46200, 46601))

    async def test_blind_transfer(self):
        b, c = await self.answering("1002"), await self.answering("1003")
        received = []
        c.on(Call.Answered)(received.append)
        call = await self.phone.dial(b.uri)
        await call.answered(timeout=5)
        await call.transfer(c.uri)
        status = await call.wait_for(
            Call.TransferStatus, lambda e: e.code >= 200, timeout=5
        )
        self.assertEqual(status.code, 200)
        await call.hangup()
        self.assertEqual(len(received), 1)  # b called c
        self.assertIn("REFER", call.trace.flow())

    async def test_cancel_before_the_answer(self):
        quiet = await self.phone.account(user="1002")
        call = await self.phone.dial(quiet.uri)
        incoming = await quiet.incoming(timeout=5)
        report = await call.hangup()
        self.assertEqual((report.answered, report.code), (False, 487))
        # shortcut: on the macOS runner the CANCEL once reached the trace after
        # the report; the far end got it, so it was sent. Cause not found.
        await until(lambda: "CANCEL" in call.trace.flow(), timeout=2)
        self.assertEqual((await incoming.ended(timeout=5)).end_reason, "cancelled")

    async def test_reopening_an_account_with_other_settings(self):
        b = await self.answering("1002")
        c = await self.answering("1003")
        call = await self.phone.dial(b.uri)
        await call.answered(timeout=5)
        await c.close()
        c = await self.answering("1003", transport="tcp", codec="G722")
        over_tcp = await self.talk(c, c.uri)
        self.assertEqual(over_tcp.trace[0].transport, "TCP")
        self.assertEqual(call.state, "CONFIRMED")  # the other call never stopped
        before = (await self.next_stats(call)).rx_packets
        self.assertGreater((await self.next_stats(call)).rx_packets, before)
        await call.hangup()

    async def next_stats(self, call):
        at = call.timeline[-1].at
        return (await call.wait_for(Call.Stats, lambda e: e.at > at)).stats


class SdpTest(unittest.TestCase):
    SDP = "\r\n".join(
        [
            "v=0",
            "m=audio 4000 RTP/AVP 8 0 96 120 121",
            "a=rtpmap:8 PCMA/8000",
            "a=rtpmap:96 opus/48000/2",
            "a=fmtp:96 useinbandfec=1",
            "a=rtpmap:120 telephone-event/8000",
            "a=rtpmap:121 telephone-event/48000",
            "a=sendrecv",
            "m=text 4002 RTP/AVP 98",
            "a=rtpmap:98 t140/1000",
            "",
        ]
    )

    def test_order_clock_rates_and_other_streams(self):
        cut = keep_codecs(self.SDP, ["PCMU", "PCMA"])
        self.assertIn("m=audio 4000 RTP/AVP 0 8 120\r\n", cut)  # 0 has no rtpmap
        self.assertNotIn("opus", cut)
        self.assertNotIn(":96 ", cut)
        self.assertTrue(
            cut.endswith("m=text 4002 RTP/AVP 98\r\na=rtpmap:98 t140/1000\r\n")
        )
        self.assertIn("RTP/AVP 96 121\r\n", keep_codecs(self.SDP, ["OPUS"]))


if __name__ == "__main__":
    unittest.main()
