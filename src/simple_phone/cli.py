"""simple-phone: a SIP phone for testing, from the terminal.

    simple-phone call 1002 --server pbx.example.com --user 1001
    simple-phone call 1002@192.0.2.10              # no account: dial a host
    simple-phone answer --profile account.json --media echo
    simple-phone options pbx.example.com
    simple-phone message 1002@pbx.example.com hello
    simple-phone doctor --profile account.json
    simple-phone devices

The password comes from $SIP_PASSWORD (or the profile's password_env), or
is asked on the terminal. Any Settings field not covered by a flag can be
set with --set name=value or in a JSON or TOML profile.

Exit status: call/answer 0 answered with audio, 1 anything else;
options/message 0 on any response, 1 on none; 130 interrupted.
"""

from __future__ import annotations

# Python 3.15+ (PEP 810): --help and --version skip PJSIP and asyncio.
__lazy_modules__ = [
    "asyncio",
    "getpass",
    "json",
    "rich.table",
    "simple_phone.call",
    "simple_phone.media",
    "simple_phone.phone",
]

import argparse
import array
import asyncio
import contextlib
import dataclasses
import getpass
import io
import json
import os
import sys
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

from rich.console import Console, Group
from rich.markup import escape
from rich.table import Table

from .call import Call
from .core.amd import LIMITS as AMD_LIMITS
from .core.amd import Detector, by_words
from .core.config import MEDIA_MODES, RECORD_MIXES
from .core.profiles import load_profile
from .media import WhisperSTT, noise, save_wav, tone
from .models import PhoneError, Settings, Timeouts, WaitTimeout
from .phone import AsyncPhone
from .version import PJSIP_VERSION, __version__

console = Console(highlight=False)
SETTINGS = {f.name for f in dataclasses.fields(Settings)}
STATE_STYLE = {"CONFIRMED": "green", "DISCONNECTED": "red", "EARLY": "yellow"}
# Settings.amd_<name> and its default, for the amd command's --amd-* options
AMD_DEFAULTS = {
    f.name.removeprefix("amd_"): f.default
    for f in dataclasses.fields(Settings)
    if f.name.removeprefix("amd_") in AMD_LIMITS
}
GENERATED = ("tone", "noise")  # --media values the command makes itself
# devices, and doctor without a server: the endpoint alone, no network, on
# any free port (another phone may hold the default one)
LOCAL = Settings(
    server="127.0.0.1", user="local", register=False, log_level=1, local_port=0
)

# -- arguments --


def parse_args(argv=None):
    # Options not given stay None, so they never override the profile.
    common = argparse.ArgumentParser(add_help=False)
    group = common.add_argument_group("account")
    add = group.add_argument
    add("--profile", help="JSON or TOML profile: Settings fields and password_env")
    add("--server", help="registrar or trunk host")
    add("--port", type=int, help="registrar port (default 5060)")
    add("--user", help="SIP user or extension")
    add("--auth-user", help="Digest login, if not --user")
    add("--domain", help="identity domain (default: --server)")
    add("--proxy", help="outbound proxy, e.g. 'sip:host:5060;lr'")
    add(
        "--no-register",
        dest="register",
        action="store_const",
        const=False,
        help="no REGISTER",
    )
    add("--transport", choices=["udp", "tcp", "tls"])
    add("--local-port", type=int, help="local SIP port (default 5070)")
    add("--rtp-port", type=int, help="first of 100 RTP ports (default 40000)")
    add("--password-env", help="variable with the password (default SIP_PASSWORD)")
    add(
        "--compact-headers",
        action="store_const",
        const=True,
        help="send header names in compact form (i:, f:, t:, v:...)",
    )
    add("--user-agent", help="User-Agent header on every request (default: none)")
    add(
        "--set",
        dest="extra",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="any other Settings field, e.g. --set srtp=mandatory",
    )

    group = common.add_argument_group("media")
    add = group.add_argument
    add(
        "--media",
        choices=(*MEDIA_MODES, *GENERATED),
        help="what to send (default silent); tone and noise are generated",
    )
    add("--wav", help="8 kHz mono WAV to send with --media wav")
    add(
        "--loop", dest="wav_loop", action="store_const", const=True, help="repeat --wav"
    )
    add(
        "--tone",
        type=float,
        metavar="HZ",
        help="frequency of --media tone (default 1000)",
    )
    add("--speaker", action="store_const", const=True, help="play received audio")
    add("--record", metavar="WAV", help="record received audio")
    add(
        "--record-mix",
        choices=RECORD_MIXES,
        help="what --record keeps: received (default), both mixed, or stereo "
        "(left received, right sent)",
    )
    add("--codec", help="auto, or names such as PCMA,PCMU,opus")
    add(
        "--no-amd",
        dest="amd",
        action="store_const",
        const=False,
        help="skip answer detection",
    )
    add(
        "--amd-initial-silence",
        dest="amd_initial_silence_ms",
        type=int,
        metavar="MS",
        help="AMD: nobody spoke this long means silence (default 2500)",
    )
    add(
        "--amd-greeting",
        dest="amd_greeting_ms",
        type=int,
        metavar="MS",
        help="AMD: speech longer than this means machine (default 2000)",
    )

    group = common.add_argument_group("output")
    add = group.add_argument
    add(
        "--timeout",
        type=float,
        default=30.0,
        help="seconds to register, to be answered, to wait for a call (default 30)",
    )
    add("--trace", action="store_true", help="one line per SIP message")
    add("--stats", action="store_true", help="RTP counters every second")
    add("-v", "--verbose", action="store_true", help="PJSIP log")

    stt = argparse.ArgumentParser(add_help=False)
    group = stt.add_argument_group("AMD words (optional: needs simple-phone[stt])")
    group.add_argument(
        "--amd-transcribe",
        type=float,
        metavar="S",
        help="transcribe S seconds with Whisper and judge the words (costly)",
    )
    group.add_argument(
        "--stt-model", default="base", help="Whisper model (default base)"
    )
    group.add_argument("--stt-language", default="en", help="e.g. pt (default en)")

    parser = argparse.ArgumentParser(
        prog="simple-phone",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    if sys.version_info >= (3, 14):  # 'optins' -> did you mean 'options'?
        parser.suggest_on_error = True
    parser.add_argument(
        "--version",
        action="version",
        version=f"simple-phone {__version__} (PJSIP {PJSIP_VERSION})",
    )
    # Not required=True: then a typo such as --verion would be reported as a
    # missing command instead of an unknown option.
    commands = parser.add_subparsers(dest="command", metavar="command")
    call = commands.add_parser("call", parents=[common, stt], help="dial and report")
    options = commands.add_parser(
        "options", parents=[common], help="send OPTIONS, print the response"
    )
    message = commands.add_parser(
        "message", parents=[common], help="send a MESSAGE, print the response"
    )
    for sub in (call, options, message):
        sub.add_argument("dest", help="number or sip: URI")
        sub.add_argument(
            "--header",
            action="append",
            default=[],
            metavar="'Name: value'",
            help="extra header, repeatable",
        )
    # not "text": that is a Settings field (real-time text)
    message.add_argument("body", metavar="text", help="the message body (text/plain)")
    answer = commands.add_parser(
        "answer", parents=[common], help="wait for one call and answer it"
    )
    for sub in (call, answer):
        sub.add_argument(
            "--duration",
            type=float,
            default=15.0,
            help="seconds connected (default 15)",
        )
        sub.add_argument("--dtmf", default="", help="digits to send once answered")
        sub.add_argument(
            "--dtmf-delay",
            type=float,
            default=2.0,
            help="seconds after the answer (default 2)",
        )
        sub.add_argument(
            "--media-delay",
            type=float,
            default=0.0,
            help="send silence for this many seconds after the answer, then --media",
        )
        sub.add_argument("--json", metavar="FILE", help="save the full report")
        sub.add_argument(
            "--save-trace",
            metavar="FILE",
            help="save the call's SIP messages without passwords and keys: text, "
            "or a capture rebuilt from the log when FILE ends in .pcapng",
        )
    answer.add_argument(
        "--answer-delay",
        type=float,
        default=0.0,
        help="let it ring this many seconds before answering",
    )
    commands.add_parser(
        "doctor",
        parents=[common],
        help="versions, codecs, devices, NAT, REGISTER, OPTIONS",
    )
    commands.add_parser("devices", help="audio devices")
    amd = commands.add_parser(
        "amd", parents=[stt], help="judge a recorded WAV with the AMD, offline (no SIP)"
    )
    amd.add_argument("wav", nargs="+", help="16-bit WAV of what the far end sent")
    amd.add_argument(
        "--answered-at",
        type=float,
        default=0.0,
        metavar="S",
        help="where the answer is in the file; before it is early media (default 0)",
    )
    for name, default in AMD_DEFAULTS.items():
        amd.add_argument(
            f"--amd-{name.removesuffix('_ms').replace('_', '-')}",
            dest=f"amd_{name}",
            type=int,
            metavar="MS" if name.endswith("_ms") else "N",
            help=f"default {default}",
        )

    opt = parser.parse_args(argv)
    if opt.command is None:
        parser.error("choose a command: " + ", ".join(commands.choices))
    if any(":" not in h for h in getattr(opt, "header", [])):
        parser.error("--header must look like 'Name: value'")
    return opt


def headers_from(opt):
    pairs = (h.split(":", 1) for h in opt.header)
    return {name.strip(): value.strip() for name, value in pairs}


def settings_from(opt):
    """Profile, then flags, then --set; returns (Settings, password_env)."""
    values = load_profile(opt.profile) if opt.profile else {}
    password_env = opt.password_env or values.pop("password_env", "SIP_PASSWORD")
    values.pop("password_env", None)
    given = {k: v for k, v in vars(opt).items() if v is not None}
    values |= {k: v for k, v in given.items() if k in SETTINGS}
    for pair in opt.extra:
        name, sep, text = pair.partition("=")
        if not sep or name not in SETTINGS:
            raise ValueError(f"--set {pair}: not a Settings field")
        try:
            values[name] = json.loads(text)  # numbers, true/false, lists
        except json.JSONDecodeError:
            values[name] = text
    # Like curl, without an account: options/message always, call/answer
    # when neither --server nor --profile is given. Flags and profile win.
    values = generated_audio(values, getattr(opt, "tone", None))
    if opt.command in ("options", "message") or not (opt.server or opt.profile):
        values = anonymous_defaults(getattr(opt, "dest", None)) | values
    values.setdefault("log_level", 4 if opt.verbose else 1)
    if not values.get("server") or not values.get("user"):
        raise ValueError("--server and --user (or --profile) are required")
    return Settings(**values), password_env


def generated_audio(values, hz=None):
    """--media tone or noise: a looped WAV made here, sent as --media wav."""
    kind = values.get("media")
    if kind not in GENERATED:
        return values
    # 1 s of a whole number of cycles loops without a click
    pcm = tone(hz or 1000, 1) if kind == "tone" else noise(5)
    path = save_wav(Path(tempfile.gettempdir()) / f"simple-phone-{kind}.wav", pcm)
    return values | {"media": "wav", "wav": str(path), "wav_loop": True}


def anonymous_defaults(dest=None):
    """Settings for a phone without an account: the From user is
    simple-phone, nothing registers, and the server is the target's host
    (for answer, which has no target: this machine)."""
    defaults = {"user": "simple-phone", "register": False}
    if dest is None:
        return defaults | {"server": "127.0.0.1"}
    target = dest.split(":", 1)[1] if dest.startswith(("sip:", "sips:")) else dest
    host = target.rpartition("@")[2].split(";")[0].rsplit(":", 1)[0]
    if "." in host or host == "localhost":
        defaults["server"] = host
    return defaults


def target_uri(dest):
    """'pbx.example.com' or 'host:5060' is a host, not an extension."""
    plain = not dest.startswith(("sip:", "sips:")) and "@" not in dest
    return f"sip:{dest}" if plain and ("." in dest or ":" in dest) else dest


def password_for(settings, variable):
    password = os.environ.get(variable)
    needed = settings.register or settings.auth_user
    if password is None and needed and sys.stdin.isatty():
        password = getpass.getpass("SIP password: ")
    return password


# -- live output --


def sip_line(event):
    msg = event.message
    arrow, style = ("→", "cyan") if msg.direction == "TX" else ("←", "magenta")
    return f"[{style}]{arrow} {msg.peer:<21} {msg.label}[/]"


def show(phone, opt):
    lines: dict[type, Callable[[Any], str]] = {
        AsyncPhone.Registration: lambda e: (
            f"[{'green' if e.code < 300 else 'red'}]REGISTER {e.code} {e.reason}[/]"
        ),
        Call.StateChanged: lambda e: (
            f"[{STATE_STYLE.get(e.state, 'blue')}]{e.state}[/] {e.code} {e.reason}"
        ),
        Call.Dtmf: lambda e: f"[bold]DTMF ←[/] {e.digit}",
        Call.Amd: lambda e: f"[bold]AMD[/] {e.amd.result} [dim]({e.amd.reason})[/]",
        AsyncPhone.Warning: lambda e: f"[yellow]warning:[/] {e.text}",
        AsyncPhone.DeviceLost: lambda e: (
            f"[yellow]sound card lost[/] ({e.direction}): {e.reason}"
        ),
    }
    if opt.verbose:
        lines[AsyncPhone.Log] = lambda e: f"[dim]{e.text}[/]"
    if opt.trace:
        lines |= {Call.Sip: sip_line, AsyncPhone.Sip: sip_line}
    if opt.stats:
        lines[Call.Stats] = lambda e: (
            f"[dim]RTP tx={e.stats.tx_packets} rx={e.stats.rx_packets} "
            f"lost={e.stats.rx_lost} jitter={e.stats.jitter_ms} ms[/]"
        )
    for kind, line in lines.items():
        phone.on(kind)(lambda event, line=line: console.print(line(event)))


# -- commands --


async def one_call(opt, settings, password):
    """Dial or answer, keep the call for --duration, hang up. Returns the
    call (None if it never started) and the error, if any."""
    timeouts = Timeouts(register=opt.timeout, setup=opt.timeout)
    # --media-delay: answer with silence; talk() sends the media later
    first = "silent" if opt.media_delay else settings.media
    stt = await load_stt(opt)
    phone = AsyncPhone(
        settings, password=password, timeouts=timeouts, media=first, stt=stt
    )
    show(phone, opt)
    call, error, words = None, None, None
    async with phone:
        try:
            if opt.command == "answer":
                console.print(f"Waiting for a call to [bold]{phone.uri}[/] …")
                call = await phone.incoming(timeout=timeouts.setup)
                console.print(f"[bold]Incoming[/] {call.remote_uri}")
                await asyncio.sleep(opt.answer_delay)  # ringing meanwhile
                await call.answer()
            else:
                phone.on(AsyncPhone.Incoming)(lambda e: e.call.reject(486))
                target = target_uri(opt.dest)
                call = await phone.dial(target, headers=headers_from(opt))
                console.print(f"[bold]Calling[/] {call.destination}")
            await call.answered(timeout=timeouts.setup)
            if stt is not None:  # prints its Call.Amd through show()
                words = asyncio.ensure_future(amd_with_words(call, opt))
            await talk(call, opt, settings)
        except asyncio.CancelledError:  # Ctrl+C: hang up and still report
            if task := asyncio.current_task():
                task.uncancel()
            error = KeyboardInterrupt()
        except PhoneError as exc:
            error = exc
        if words is not None and not words.done():
            words.cancel()  # the call ended before the transcript
        if call is not None:
            with contextlib.suppress(PhoneError):
                await call.hangup()
    return call, error


async def load_stt(opt):
    """WhisperSTT for --amd-transcribe, loaded before the call; or None."""
    if not getattr(opt, "amd_transcribe", None):
        return None
    stt = WhisperSTT(opt.stt_model, language=opt.stt_language)
    try:
        await stt.load()
    except RuntimeError as exc:  # faster-whisper missing, model not found...
        raise PhoneError(str(exc)) from exc
    return stt


async def amd_with_words(call, opt):
    with contextlib.suppress(PhoneError):
        await call.amd(timeout=opt.duration, transcribe=opt.amd_transcribe)


async def talk(call, opt, settings):
    """After the answer: --media at --media-delay and --dtmf at --dtmf-delay.
    Returns after --duration, or sooner if the far end hangs up."""
    loop = asyncio.get_running_loop()
    start = loop.time()

    async def send_media():
        await call.send(settings.media, settings.wav, loop=settings.wav_loop)
        console.print(f"[bold]Media →[/] {opt.media or settings.media}")

    async def send_dtmf():
        try:
            await call.dtmf(opt.dtmf)
            console.print(f"[bold]DTMF →[/] {opt.dtmf}")
        except PhoneError as exc:  # e.g. no telephone-event: the call goes on
            console.print(f"[yellow]DTMF not sent:[/] {exc}")

    steps = [(opt.media_delay, "--media", send_media)] if opt.media_delay else []
    steps += [(opt.dtmf_delay, "--dtmf", send_dtmf)] if opt.dtmf else []
    for at, name, step in sorted(steps, key=lambda s: s[0]):
        if at >= opt.duration:  # skip it, but still stay connected --duration
            console.print(
                f"[yellow]{name} not sent:[/] its delay is not before --duration"
            )
            continue
        if await ended_within(call, start + at - loop.time()):
            return
        await step()
    await ended_within(call, start + opt.duration - loop.time())


async def request(opt, settings, password):
    """options / message: send one request outside a call and print the
    response, like curl. Exit 0 on any response, 1 on none."""
    phone = AsyncPhone(
        settings, password=password, timeouts=Timeouts(register=opt.timeout)
    )
    show(phone, opt)
    received = []
    phone.on(AsyncPhone.Sip)(lambda e: received.append(e.message))
    method, extra = opt.command.upper(), {"headers": headers_from(opt)}
    target = target_uri(opt.dest)
    async with phone:
        if method == "OPTIONS":
            response = await phone.options(target, timeout=opt.timeout, **extra)
        else:
            response = await phone.message(
                target, opt.body, timeout=opt.timeout, **extra
            )
        await asyncio.sleep(0)  # the SIP log of the response
    full = next(
        (
            m
            for m in reversed(received)
            if m.direction == "RX"
            and m.cseq_method == method
            and m.code == response.code
        ),
        None,
    )
    if full is None:
        console.print(status_style(response.code, f"{response.code} {response.reason}"))
    else:
        print_message(full)
    if response.code in (401, 407):
        console.print(
            "[dim]PJSUA sends it without credentials, so a PBX that challenges it answers 401.[/]"
        )
    return 0  # like curl: an answer, whatever its code, is a success


def status_style(code, text):
    style = "green" if code < 300 else "yellow" if code < 400 else "red"
    return f"[bold {style}]{escape(text)}[/]"


def print_message(message):
    """A SIP message like an HTTP client prints a response."""
    head, _, body = message.raw.replace("\r\n", "\n").partition("\n\n")
    first, *lines = head.split("\n")
    console.print(status_style(message.code or 0, first), soft_wrap=True)
    for line in lines:
        name, sep, value = line.partition(":")
        console.print(f"[cyan]{escape(name)}[/]{sep}{escape(value)}", soft_wrap=True)
    if body.strip():
        console.print()
        console.print(escape(body.rstrip()), soft_wrap=True)
    if message.truncated:
        console.print("[dim](truncated)[/]")


async def ended_within(call, seconds):
    try:
        await call.ended(timeout=max(seconds, 0.01))
        return True
    except WaitTimeout:
        return False


def summary(call, error):
    """Print the report; returns the exit status."""
    report = call.report if call is not None else None
    streams = report.raw.get("streams", []) if report else []
    result, status, style = outcome(report, streams, error)
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_row("result", f"[bold {style}]{result}[/]")
    if error is not None and not isinstance(error, KeyboardInterrupt):
        table.add_row("error", f"[red]{error}[/]")
    if report is not None:
        report_rows(table, call, report)
    console.print()
    console.print(table)
    if streams:
        console.print(streams_table(streams))
        console.print(
            "[dim]MOS is estimated from loss, jitter and RTT. TX loss and "
            "jitter need RTCP from the peer; '-' means no sample.[/]"
        )
    return status


def outcome(report, streams, error):
    """(result, exit status, colour) of the call."""
    if isinstance(error, KeyboardInterrupt):
        return "INTERRUPTED", 130, "yellow"
    if report is None or not report.answered:
        return "FAILED", 1, "red"
    if not streams:
        return "NO MEDIA", 1, "red"  # no codec in common
    return "ANSWERED", 0, "green"


def report_rows(table, call, report):
    table.add_row("SIP", f"{report.code} {report.reason}")
    table.add_row("remote", str(report.raw.get("remote_uri")))
    table.add_row("call-id", str(report.raw.get("call_id")))
    table.add_row("answer time", f"{report.answer_time_seconds} s")
    table.add_row("connected", f"{report.connected_seconds} s")
    if report.ended_by:
        cause = f" ({escape(report.end_cause)})" if report.end_cause else ""
        table.add_row("ended", f"{report.end_reason}, {report.ended_by}{cause}")
    verdicts = [e.amd for e in call.timeline if isinstance(e, Call.Amd)]
    amd = verdicts[-1] if verdicts else report.amd  # the words come last
    if amd:
        table.add_row("AMD", f"{amd.result} ({escape(amd.reason)})")
    if call.dtmf_received:
        durations = [d["duration_ms"] for d in report.raw.get("dtmf_received", [])]
        ms = ", ".join("?" if d is None else str(d) for d in durations)
        digits = call.dtmf_received
        table.add_row("DTMF ←", f"{digits} ({ms} ms)" if ms else digits)


def streams_table(streams):
    """One table per RTP stream: what is the same for both directions goes in
    the title, so the rows fit 80 columns. A value never ends in an ellipsis."""
    tables = []
    for s in streams:
        source = s.get("source_rtp")
        title = (
            f"stream {s['media_index']}.{s['generation']}  "
            f"{s['codec']}/{s['clock_rate_hz']}  remote {s['remote_rtp']}"
        )
        if source and source != s["remote_rtp"]:
            title += f"  (RTP from {source})"  # NAT, or a media relay
        table = Table(title=escape(title), title_justify="left")
        for name in (
            "dir",
            "PT",
            "SSRC",
            "packets",
            "lost",
            "jitter ms",
            "RTT ms",
            "MOS",
        ):
            table.add_column(name, overflow="fold")
        for name in ("tx", "rx"):
            d = s[name]
            table.add_row(
                name.upper(),
                dash(s.get(f"{name}_pt")),
                hex_or_dash(s.get("ssrc" if name == "tx" else "peer_ssrc")),
                str(d["packets"]),
                str(d["lost_packets"]),
                dash((d.get("jitter_ms") or {}).get("mean")),
                dash((s.get("rtt_ms") or {}).get("mean")),
                dash(s.get("mos_estimated")),
            )
        tables.append(table)
    return Group(*tables)


def dash(value):
    return "-" if value is None else f"{value:g}"


def hex_or_dash(value):
    return "-" if value is None else f"{value:08x}"


def save_json(path, call, error):
    data = dict(call.report.raw) if call is not None and call.report else {}
    data["error"] = str(error) if error else None
    Path(path).write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    console.print(f"[dim]report saved to {path}[/]")


def judge_files(opt):
    """simple-phone amd: replay WAVs through the AMD and print each decision."""
    given = {f"amd_{n}": getattr(opt, f"amd_{n}") for n in AMD_DEFAULTS}
    given = {k: v for k, v in given.items() if v is not None}
    Settings(server="x", user="x", **given)  # checks the ranges
    limits = {k.removeprefix("amd_"): v for k, v in given.items()}
    stt = asyncio.run(load_stt(opt))
    for path in opt.wav:
        decisions, seconds = judge_wav(path, opt.answered_at, limits)
        if stt is not None:
            decisions += judge_words(stt, path, opt, decisions)
        table = Table("at", "result", "reason", "words", "voice", "quiet first")
        for d in decisions:
            table.add_row(
                f"{d['after_ms'] / 1000 + opt.answered_at:.2f} s",
                f"[bold]{d['result']}[/]",
                escape(d["reason"]),
                str(d["words"]),
                f"{d['voice_ms']} ms",
                f"{d['leading_silence_ms']} ms",
            )
        console.print(f"[bold]{escape(path)}[/] ({seconds:.1f} s)")
        console.print(table if decisions else "[yellow]no decision[/]")
    return 0


def judge_words(stt, path, opt, decisions):
    """The decision the transcript's words add, if any (a list of 0 or 1)."""
    text = asyncio.run(transcribe_wav(stt, path, opt))
    console.print(f"[dim]transcript:[/] {escape(text) or '(nothing)'}")
    better = by_words(decisions[-1], text) if decisions else None
    return [better] if better else []


async def transcribe_wav(stt, path, opt):
    """--amd-transcribe seconds of the file, from the answer, as text."""
    with wave.open(str(path), "rb") as audio:
        rate, channels = audio.getframerate(), audio.getnchannels()
        audio.setpos(min(int(opt.answered_at * rate), audio.getnframes()))
        pcm = audio.readframes(int(opt.amd_transcribe * rate))
    if channels > 1:
        pcm = array.array("h", pcm)[::channels].tobytes()
    return (await stt.transcribe(pcm, rate)).strip() if pcm else ""


def judge_wav(path, answered_at, limits):
    """Every decision the AMD takes on a WAV, and the file's length."""
    with wave.open(str(path), "rb") as audio:
        if audio.getsampwidth() != 2:
            raise ValueError(f"{path}: only 16-bit PCM WAV files")
        rate, channels = audio.getframerate(), audio.getnchannels()
        pcm = audio.readframes(audio.getnframes())
    if channels > 1:  # the first channel
        pcm = array.array("h", pcm)[::channels].tobytes()
    detector = Detector(rate, **limits)
    frame, answer_at = rate // 50 * 2, int(answered_at * rate) * 2
    decisions, seen = [], 0
    for i in range(0, len(pcm), frame):
        if detector.hints is None and i >= answer_at:
            detector.answered(answered_at, ringing=True, early_media=answered_at > 0)
        detector.feed(pcm[i : i + frame])
        if detector.version != seen:
            seen = detector.version
            decisions.append(dict(detector.result or {}))
    if detector.hints is None:  # the file ended before the answer
        detector.unanswered(487, "Request Terminated")
        if detector.version != seen:
            decisions.append(dict(detector.result or {}))
    return decisions, len(pcm) / 2 / rate


async def devices():
    async with AsyncPhone(LOCAL) as phone:
        found = await phone.devices()
    table = Table("id", "name", "in", "out")
    for d in found:
        table.add_row(str(d["id"]), d["name"], str(d["inputs"]), str(d["outputs"]))
    console.print(table if found else "[yellow]no audio devices[/]")
    return 0


async def doctor(opt, settings, password, network=True):
    python = sys.version.split()[0]
    console.print(
        f"simple-phone {__version__} · PJSIP {PJSIP_VERSION} · Python {python}"
    )
    table = Table("check", "result", show_header=False, box=None, padding=(0, 2))
    healthy = True

    def row(name, ok, text):
        nonlocal healthy
        healthy = healthy and ok
        mark = "[green]✓[/]" if ok else "[red]✗[/]"
        table.add_row(f"{mark} {name}", text)

    async with AsyncPhone(settings, password=password) as phone:
        codecs = [c["id"] for c in await phone.codecs() if c["priority"]]
        row("codecs", bool(codecs), ", ".join(codecs) or "none")
        row("audio devices", True, str(len(await phone.devices())))
        if not network:
            console.print(table)
            return 0
        if settings.stun_servers:
            await probe(row, "NAT", nat_check(phone, opt.timeout))
        if settings.register:
            await probe(row, "REGISTER", register_check(phone, opt.timeout))
        target = f"sip:{settings.server}:{settings.port}"
        await probe(row, f"OPTIONS {target}", options_check(phone, target, opt.timeout))
    console.print(table)
    return 0 if healthy else 1


async def probe(row, name, check):
    """One doctor row from `check`, which returns (ok, text)."""
    try:
        ok, text = await check
    except PhoneError as exc:
        ok, text = False, str(exc)
    row(name, ok, text)


async def nat_check(phone, timeout):
    nat = await phone.nat_type(timeout)
    return nat.ok, nat.type if nat.ok else nat.reason


async def register_check(phone, timeout):
    await phone.wait_registered(timeout)
    return True, str(phone.reg)


async def options_check(phone, target, timeout):
    response = await phone.options(target, timeout=timeout)
    # 401/407 is an answer too: PJSUA sends OPTIONS without credentials
    answered = response.code < 300 or response.code in (401, 407)
    return answered, f"{response.code} {response.reason}"


def main(argv=None):
    # A Windows pipe or legacy console is cp1252: print "?" for an arrow or a
    # check mark instead of failing with UnicodeEncodeError.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
    opt = parse_args(argv)
    try:
        if opt.command == "devices":
            return asyncio.run(devices())
        if opt.command == "amd":
            return judge_files(opt)
        if opt.command == "doctor" and not (opt.server or opt.profile):
            return asyncio.run(doctor(opt, LOCAL, None, network=False))
        settings, password_env = settings_from(opt)
        password = password_for(settings, password_env)
        if opt.command == "doctor":
            return asyncio.run(doctor(opt, settings, password))
        if opt.command in ("options", "message"):
            return asyncio.run(request(opt, settings, password))
        call, error = asyncio.run(one_call(opt, settings, password))
        if opt.json:
            save_json(opt.json, call, error)
        if opt.save_trace and call is not None:
            console.print(f"[dim]trace saved to {call.trace.save(opt.save_trace)}[/]")
        return summary(call, error)
    except KeyboardInterrupt:
        return 130
    except (PhoneError, ValueError, OSError) as exc:
        console.print(f"[red]error:[/] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
