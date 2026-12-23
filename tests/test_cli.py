import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path

from rich.console import Console

from simple_phone import Settings, cli
from simple_phone.media import noise, save_wav, silence

# Plain text wherever the tests run: a terminal, or FORCE_COLOR, adds colour
# codes that the assertions on the output do not expect.
cli.console = Console(highlight=False, force_terminal=False, color_system=None)
for name in ("FORCE_COLOR", "TTY_COMPATIBLE"):  # the commands run as subprocesses
    os.environ.pop(name, None)

LOCAL = ["--server", "127.0.0.1", "--no-register"]
# Not the default 5070: another phone on this machine may hold it.
PORT = ["--local-port", "5089"]


class ArgumentsTest(unittest.TestCase):
    def test_profile_then_flags_then_set(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(
                {
                    "server": "pbx",
                    "user": "1001",
                    "media": "echo",
                    "password_env": "PW",
                },
                f,
            )
        opt = cli.parse_args(
            ["call", "1002", "--profile", f.name, "--user", "1009",
             "--set", "srtp=optional", "--set", "ice=true"]
        )  # fmt: skip
        settings, password_env = cli.settings_from(opt)
        self.assertEqual((settings.server, settings.user), ("pbx", "1009"))
        self.assertEqual((settings.media, settings.srtp), ("echo", "optional"))
        self.assertIs(settings.ice, True)
        self.assertEqual(password_env, "PW")
        Path(f.name).unlink()

    def test_targets_become_uris(self):
        settings = Settings(server="pbx", user="1001")
        self.assertEqual(settings.uri("1002"), "sip:1002@pbx")
        self.assertEqual(settings.uri("1002@host:5094"), "sip:1002@host:5094")
        self.assertEqual(settings.uri("sips:1002@host"), "sips:1002@host")

    def test_without_an_account_the_target_is_enough(self):
        opt = cli.parse_args(["options", "proxy.example.com"])
        settings, _ = cli.settings_from(opt)
        self.assertEqual(
            (settings.server, settings.user), ("proxy.example.com", "simple-phone")
        )
        self.assertIs(settings.register, False)
        self.assertEqual(cli.target_uri("proxy.example.com"), "sip:proxy.example.com")
        self.assertEqual(cli.target_uri("1002"), "1002")
        opt = cli.parse_args(["message", "sip:1002@pbx.example.com:5080", "hello"])
        settings, _ = cli.settings_from(opt)
        self.assertEqual(settings.server, "pbx.example.com")
        self.assertIs(settings.text, False)  # the body is not Settings.text
        answer, _ = cli.settings_from(cli.parse_args(["answer"]))
        self.assertEqual((answer.server, answer.user), ("127.0.0.1", "simple-phone"))
        opt = cli.parse_args(["call", "1002", "--server", "pbx", "--user", "1001"])
        self.assertIs(cli.settings_from(opt)[0].register, True)  # an account registers
        with self.assertRaises(ValueError):  # an extension says nothing of the server
            cli.settings_from(cli.parse_args(["options", "1002"]))

    def test_a_typo_names_the_typo(self):
        for argv, expected in (
            (["--verion"], "unrecognized arguments: --verion"),
            (
                ["optins"],
                "meant 'options'" if sys.version_info >= (3, 14) else "invalid choice",
            ),
            ([], "choose a command"),
        ):
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit):
                cli.parse_args(argv)
            self.assertIn(expected, errors.getvalue())

    def test_tone_and_noise_become_a_looped_wav(self):
        for media in ("tone", "noise"):
            opt = cli.parse_args(
                ["call", "1002@127.0.0.1", "--media", media, "--tone", "425"]
            )
            settings, _ = cli.settings_from(opt)
            self.assertEqual((settings.media, settings.wav_loop), ("wav", True))
            self.assertTrue(Path(settings.wav).exists())

    def test_toml_profile_reads_like_json(self):
        folder = Path(tempfile.mkdtemp())
        values = {"server": "pbx", "user": "1001", "codec": "PCMA,PCMU"}
        (folder / "a.json").write_text(json.dumps(values), encoding="utf-8")
        (folder / "a.toml").write_text(
            'server = "pbx"\nuser = "1001"\ncodec = "PCMA,PCMU"\n', encoding="utf-8"
        )
        loaded = [
            cli.settings_from(cli.parse_args(["call", "1002", "--profile", str(path)]))
            for path in (folder / "a.json", folder / "a.toml")
        ]
        self.assertEqual(loaded[0], loaded[1])

    def test_example_profiles_are_valid(self):
        folder = Path(__file__).resolve().parents[1] / "examples" / "accounts"
        for path in [*folder.glob("*.json"), *folder.glob("*.toml")]:
            with self.subTest(path.name):
                opt = cli.parse_args(["call", "1002", "--profile", str(path)])
                cli.settings_from(opt)

    def test_amd_judges_a_recording(self):
        folder = Path(tempfile.mkdtemp())
        late = save_wav(folder / "late.wav", silence(3) + noise(6))
        decisions, seconds = cli.judge_wav(late, 0, {})
        self.assertEqual([d["result"] for d in decisions], ["silence", "machine"])
        self.assertAlmostEqual(seconds, 9)
        early = save_wav(folder / "early.wav", noise(2))  # never answered
        decisions, _ = cli.judge_wav(early, 5, {})
        self.assertEqual([d["result"] for d in decisions], ["sit"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(
                cli.main(["amd", str(late), "--amd-initial-silence", "5000"]), 0
            )
        self.assertIn("machine", output.getvalue())
        self.assertNotIn("silence", output.getvalue())

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            cli.settings_from(cli.parse_args(["call", "1", "--server", "x"]))
        with self.assertRaises(ValueError):
            opt = cli.parse_args(["answer", "--server", "x", "--user", "y",
                                  "--set", "nope=1"])  # fmt: skip
            cli.settings_from(opt)
        with self.assertRaises(SystemExit):
            cli.parse_args(["call", "1", "--header", "no colon"])


class CommandsTest(unittest.TestCase):
    def test_a_cp1252_console_does_not_crash(self):
        # Windows pipes: no arrows or check marks in that encoding
        env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
        done = subprocess.run(
            [sys.executable, "-m", "simple_phone.cli", "doctor"],
            env=env, capture_output=True, text=True, encoding="cp1252", timeout=60,
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("UnicodeEncodeError", done.stderr)

    def test_doctor_without_a_server(self):
        self.assertEqual(cli.main(["doctor"]), 0)

    def test_call_and_answer(self):
        answer = subprocess.Popen(
            [sys.executable, "-m", "simple_phone.cli", "answer", *LOCAL,
             "--user", "1002", "--local-port", "5093", "--rtp-port", "41400",
             "--media", "echo", "--duration", "5", "--timeout", "15"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
        )  # fmt: skip
        self.addCleanup(answer.kill)
        time.sleep(1.5)  # its endpoint starts
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "call.json"
            trace, wav = Path(folder) / "call.txt", Path(folder) / "call.wav"
            status = cli.main(
                ["call", "sip:1002@127.0.0.1:5093", *LOCAL, *PORT, "--user", "1001",
                 "--duration", "2", "--dtmf", "7", "--dtmf-delay", "0.5",
                 "--json", str(report), "--save-trace", str(trace),
                 "--record", str(wav), "--record-mix", "stereo"]
            )  # fmt: skip
            self.assertEqual(status, 0)
            self.assertIn("INVITE (SDP)", trace.read_text(encoding="utf-8"))
            with wave.open(str(wav)) as file:
                self.assertEqual(file.getnchannels(), 2)
            self.assertEqual(json.loads(report.read_text())["ended_by"], "local")
            self.assertTrue(json.loads(report.read_text())["answered"])
        output, _ = answer.communicate(timeout=20)
        self.assertEqual(answer.returncode, 0, output)
        self.assertRegex(output, r"DTMF \S 7")  # "←", or "?" in a cp1252 pipe

    def test_call_and_answer_without_an_account(self):
        answer = subprocess.Popen(
            [sys.executable, "-m", "simple_phone.cli", "answer", "--local-port", "5099",
             "--rtp-port", "42600", "--media", "echo", "--duration", "3", "--timeout", "15"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.addCleanup(answer.wait)
        self.addCleanup(answer.kill)
        time.sleep(1.5)  # its endpoint starts
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            # --dtmf-delay (2 s by default) is past --duration: no DTMF, but
            # the call still lasts --duration instead of hanging up at once.
            status = cli.main(
                ["call", "127.0.0.1:5099", *PORT, "--duration", "1", "--dtmf", "1"]
            )
        self.assertEqual(status, 0, output.getvalue())
        self.assertIn("--dtmf not sent", output.getvalue())
        self.assertRegex(output.getvalue(), r"connected +(0\.9|1\.)")

    def test_media_starts_after_its_delay(self):
        answer = subprocess.Popen(
            [sys.executable, "-m", "simple_phone.cli", "answer", "--local-port", "5102",
             "--rtp-port", "43200", "--answer-delay", "1", "--duration", "4",
             "--timeout", "15"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.addCleanup(answer.wait)
        self.addCleanup(answer.kill)
        time.sleep(1.5)  # its endpoint starts
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = cli.main(["call", "127.0.0.1:5102", *PORT, "--media", "noise",
                               "--media-delay", "1", "--duration", "2"])  # fmt: skip
        self.assertEqual(status, 0, output.getvalue())
        self.assertIn("Media → noise", output.getvalue())
        self.assertRegex(output.getvalue(), r"answer time +[1-9]\.\d")  # --answer-delay

    def test_options_and_message_print_the_response(self):
        far = subprocess.Popen(
            [sys.executable, "-m", "simple_phone.cli", "answer", *LOCAL,
             "--user", "1002", "--local-port", "5094", "--rtp-port", "41600",
             "--timeout", "15"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.addCleanup(far.wait)
        self.addCleanup(far.kill)
        time.sleep(1.5)  # its endpoint starts
        for command in (["options"], ["message"]):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                args = [
                    *command,
                    "127.0.0.1:5094",
                    *PORT,
                ]  # like curl: the target alone
                if command == ["message"]:
                    args.append("hello")
                status = cli.main([*args, "--header", "X-Test: 1"])
            self.assertEqual(status, 0, output.getvalue())
            self.assertIn("SIP/2.0 200 OK", output.getvalue())
            self.assertIn("CSeq:", output.getvalue())

    def test_a_startup_error_is_an_error_line_not_a_traceback(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = cli.main(
                ["call", "1", *LOCAL, *PORT, "--user", "1001", "--codec", "nope"]
            )
        self.assertEqual(status, 1)
        self.assertIn("error: Codec unavailable", output.getvalue())


NULL_SOUND_CARD = """
pcm.!default { type null hint { show on description "Null (default)" } }
pcm.nulldev { type null hint { show on description "Null device" } }
pcm.noisy {
    type file slave.pcm nulldev file /dev/null infile "NOISE" format raw
    hint { show on description "A microphone that hears noise" }
}
pcm.broken { type hw card 99 hint { show on description "Does not open" } }
# PJSIP opens the control of every real card: without this, a machine that
# has one fails with "Invalid CTL hw:0" (CI has no card).
ctl.hw { @args [ CARD ] @args.CARD { type string } type hw card $CARD }
"""


PLAY_ON_SPEAKER = """
import asyncio, contextlib, tempfile, threading, time
from simple_phone import AsyncPhone, Phone
from simple_phone.media import noise, save_wav

PATH = tempfile.mktemp(suffix=".wav")
save_wav(PATH, noise(0.5))
SETTINGS = dict(server="127.0.0.1", user="1001", register=False, log_level=0)

async def main():
    path = PATH
    async with AsyncPhone(local_port=5097, rtp_port=42000, **SETTINGS) as phone:
        started = time.monotonic()
        await phone.play(path)  # returns once played
        assert 0.4 < time.monotonic() - started < 3
        started = time.monotonic()
        async with phone.playing(path) as sound:  # the block goes on meanwhile
            assert time.monotonic() - started < 0.4
            await asyncio.sleep(0.2)
            sound.pause()
            await asyncio.sleep(1.5)  # PJSIP closes an idle card after 1 s
            sound.resume()
            await asyncio.wait_for(sound.wait(), 3)
        assert time.monotonic() - started > 1.9
        async with phone.playing(path, loop=True):
            await asyncio.sleep(0.7)  # longer than the file
        async with phone.playing(path, start=0.3) as sound:
            assert 0.25 < sound.position() < 0.5
        assert await phone._run(lambda: len(phone._endpoint.local_players)) == 0
        ring = asyncio.create_task(phone.play(path, loop=True))
        await asyncio.sleep(1.2)
        assert not ring.done()  # a loop plays until cancelled
        ring.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await ring
        endpoint = phone._endpoint
        for after in (0, 0.002, 0.05):  # cancelled while it starts: no player left
            for loop in (False, True):
                task = asyncio.create_task(phone.play(path, loop=loop))
                await asyncio.sleep(after)
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await asyncio.sleep(0.2)
        assert await phone._run(lambda: len(endpoint.local_players)) == 0
        assert await phone._run(lambda: endpoint.audio[0]) is False  # card closed

asyncio.run(main())

with Phone(local_port=5097, rtp_port=42000, **SETTINGS) as phone:  # no await
    started = time.monotonic()
    ring = phone.play(PATH, loop=True)  # returns at once
    assert time.monotonic() - started < 1
    time.sleep(1)
    assert not ring.done()
    ring.cancel()  # stops it, with no thread of our own
    time.sleep(0.3)
    assert phone._run(lambda: len(phone._endpoint.local_players)) == 0
    phone.play(PATH)  # once: blocks until played
    started = time.monotonic()
    with phone.playing(PATH) as sound:
        threading.Timer(0.2, sound.pause).start()  # from another thread
        threading.Timer(1.2, sound.resume).start()
        sound.wait()
    assert time.monotonic() - started > 1.4
    with phone.account(user="1002", local_port=5098, rtp_port=42200) as far:
        assert "1002" in far.uri
    assert phone._run(lambda: len(phone._endpoint.accounts)) == 1
"""


DEVICES_DURING_A_CALL = """
import asyncio
from simple_phone import AsyncPhone, Call, pjsua2 as pj

async def main():
    settings = dict(server="127.0.0.1", register=False, log_level=0)
    async with AsyncPhone(
        user="1001", local_port=5097, rtp_port=42000, speaker=True, **settings
    ) as phone:
        other = await phone.account(user="1002")
        other.on(AsyncPhone.Incoming)(lambda e: e.call.answer(media="echo"))
        lost = []
        phone.on(AsyncPhone.DeviceLost)(lost.append)
        endpoint = phone._endpoint
        audio = lambda: phone._run(lambda: endpoint.audio)

        async def rtp_flows(call):
            before = call.timeline[-1].at
            first = await call.wait_for(Call.Stats, lambda e: e.at > before)
            later = await call.wait_for(
                Call.Stats, lambda e: e.stats.rx_packets > first.stats.rx_packets + 20
            )

        async with phone.call(other.uri) as call:
            assert (await audio())[0] is True
            await phone.configure(playback_device=1)  # swapped during the call
            assert (await audio())[3] == 1
            assert other.settings.playback_device == 1  # one card for everyone
            await rtp_flows(call)
            try:
                await phone.configure(playback_device=99)
            except ValueError as error:
                assert "no such audio device" in str(error)
            else:
                raise AssertionError("device 99 was accepted")
            assert (await audio())[3] == 1 and phone.settings.playback_device == 1

            def unplug():  # what PJMEDIA publishes when the card fails
                prm = pj.OnMediaEventParam()
                prm.ev.type = pj.PJMEDIA_EVENT_AUD_DEV_ERROR
                prm.ev.data.audDevError.dir = pj.PJMEDIA_DIR_PLAYBACK
                prm.ev.data.audDevError.status = 120019  # ENODEV
                endpoint.lib.onMediaEvent(prm)
                endpoint.lib.onMediaEvent(prm)  # the other direction, too

            await phone._run(unplug)
            await rtp_flows(call)  # the call goes on without the card
            assert len(lost) == 1 and lost[0].direction == "playback", lost
            assert (await audio()) == (False,)
            third = await phone.account(user="1003")
            third.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
            async with other.call(third.uri):  # a new call does not need it
                assert (await audio()) == (False,)
            await phone.configure(playback_device=None)  # plugged in again
            assert (await audio())[0] is True
            await rtp_flows(call)
        assert phone.errors == [], phone.errors

asyncio.run(main())
"""


RECORD_THE_MICROPHONE = """
import asyncio, os, tempfile, wave
from pathlib import Path
from simple_phone import AsyncPhone, Phone, PhoneError
from simple_phone.media import rms

FOLDER = Path(tempfile.mkdtemp())
SETTINGS = dict(server="127.0.0.1", user="1001", register=False, log_level=0,
                local_port=5097, rtp_port=42000)

def recorded(path):
    with wave.open(str(path), "rb") as audio:
        assert audio.getframerate() == 16000 and audio.getnchannels() == 1
        return audio.readframes(audio.getnframes())

async def sound_arrives(phone):  # in the newest recording
    # The null card has no clock: its two threads never sleep, and can keep the
    # bridge waiting on a small machine.
    recordings = phone._endpoint.local_recordings
    for _ in range(50):
        if await phone._run(lambda: list(recordings.values())[-1].file.tell()):
            break
        await asyncio.sleep(0.1)

async def main():
    async with AsyncPhone(**SETTINGS) as phone:
        endpoint = phone._endpoint
        names = [d["name"] for d in await phone.devices()]
        await phone.configure(capture_device=names.index("noisy"))
        async with phone.recording(FOLDER / "a.wav") as microphone:
            levels = []
            for _ in range(250):  # the meter moves once sound arrives
                levels.append(await microphone.level())
                if levels[-1]:
                    break
                await asyncio.sleep(0.02)
            assert 0 < levels[-1] <= 100, levels
            async with phone.recording(FOLDER / "b.wav"):  # two at once
                await sound_arrives(phone)
            assert recorded(FOLDER / "b.wav")  # complete, and the other goes on
        pcm = recorded(FOLDER / "a.wav")
        assert rms(pcm) > 0  # the null card runs through the noise, then silence
        assert await phone._run(lambda: endpoint.audio) == (False,)  # card closed

        account = await phone.account(user="1002")  # closed inside its blocks
        async with account.recording(FOLDER / "d.wav"):
            async with account.playing(FOLDER / "a.wav", loop=True):
                await sound_arrives(phone)
                await account.close()
        assert recorded(FOLDER / "d.wav")
        left = lambda: (endpoint.local_recordings, endpoint.local_players)
        assert await phone._run(left) == ({}, {}), await phone._run(left)

        kept = FOLDER / "kept.wav"
        kept.write_bytes(b"mine")
        await phone.configure(capture_device=names.index("broken"))
        try:
            async with phone.recording(kept):
                raise AssertionError("the broken device opened")
        except PhoneError as error:
            print(error)
        assert kept.read_bytes() == b"mine"  # no card, no new file
        assert await phone._run(lambda: endpoint.local_recordings) == {}
        await phone.configure(capture_device=names.index("noisy"))

        for after in (0, 0.002, 0.05):  # cancelled while it starts
            async def record():
                async with phone.recording(FOLDER / "c.wav"):
                    await asyncio.sleep(5)
            task = asyncio.create_task(record())
            await asyncio.sleep(after)
            task.cancel()
            await asyncio.wait({task})
        await asyncio.sleep(0.2)
        assert await phone._run(lambda: endpoint.local_recordings) == {}

asyncio.run(main())

with Phone(**SETTINGS) as phone:  # no await
    with phone.recording(FOLDER / "sync.wav") as microphone:
        assert microphone.level() == 0  # the default device is silent
    recorded(FOLDER / "sync.wav")
"""


@unittest.skipUnless(sys.platform == "linux", "ALSA null devices")
class SoundCardTest(unittest.TestCase):
    """mic, speaker and device ids, on ALSA null devices (no hardware)."""

    def run_cli(self, *args, wait=True):
        command = [sys.executable, "-m", "simple_phone.cli", *args]
        output = subprocess.PIPE if wait else subprocess.DEVNULL
        process = subprocess.Popen(
            command,
            env=self.env,
            text=True,
            errors="replace",
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        if not wait:
            self.addCleanup(process.wait)
            self.addCleanup(process.kill)
            return process
        output, _ = process.communicate(timeout=60)
        return process.returncode, output

    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        # The null card reads a minute of it in a second or so
        (folder / "noise.raw").write_bytes(noise(60, rate=16000) * 10)
        (folder / "alsa.conf").write_text(
            NULL_SOUND_CARD.replace("NOISE", str(folder / "noise.raw"))
        )
        self.env = {**os.environ, "ALSA_CONFIG_PATH": str(folder / "alsa.conf")}

    def test_devices_have_numeric_ids(self):
        status, output = self.run_cli("devices")
        self.assertEqual(status, 0, output)
        self.assertRegex(output, r"1 +\S nulldev")  # "│", or "|" in cp1252

    def test_phone_play_on_the_speaker(self):
        self.run_script(PLAY_ON_SPEAKER)

    def test_devices_swap_and_fail_during_a_call(self):
        self.run_script(DEVICES_DURING_A_CALL)

    def test_phone_recording_the_microphone(self):
        self.run_script(RECORD_THE_MICROPHONE)

    def run_script(self, source):
        script = Path(tempfile.mkdtemp()) / "script.py"
        script.write_text(source)
        process = subprocess.run(
            [sys.executable, str(script)], env=self.env, capture_output=True,
            text=True, errors="replace", timeout=60,
        )  # fmt: skip
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)

    def test_mic_and_speaker_on_a_chosen_device(self):
        self.run_cli("answer", *LOCAL, "--user", "1002", "--local-port", "5095",
                     "--rtp-port", "41800", "--media", "echo", "--speaker",
                     "--duration", "3", "--timeout", "20", wait=False)  # fmt: skip
        time.sleep(1.5)  # its endpoint starts
        status, output = self.run_cli(
            "call", "sip:1002@127.0.0.1:5095", *LOCAL, *PORT, "--user", "1001",
            "--media", "mic", "--speaker", "--set", "capture_device=1",
            "--set", "playback_device=1", "--duration", "2",
        )  # fmt: skip
        self.assertEqual(status, 0, output)

    def test_an_unknown_device_is_an_error(self):
        status, output = self.run_cli(
            "call", "1", *LOCAL, *PORT, "--user", "1001", "--media", "mic",
            "--set", "capture_device=99",
        )  # fmt: skip
        self.assertEqual(status, 1)
        self.assertIn("capture_device=99: no such audio device", output)
        self.assertNotIn("Traceback", output)


if __name__ == "__main__":
    unittest.main()
