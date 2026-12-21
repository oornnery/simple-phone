# simple-phone

[![PyPI](https://img.shields.io/pypi/v/simple-phone)](https://pypi.org/project/simple-phone/)
[![Python](https://img.shields.io/pypi/pyversions/simple-phone)](https://pypi.org/project/simple-phone/)
[![Downloads](https://img.shields.io/pypi/dm/simple-phone)](https://pypistats.org/packages/simple-phone)
[![CI](https://github.com/oornnery/simple-phone/actions/workflows/ci.yml/badge.svg)](https://github.com/oornnery/simple-phone/actions/workflows/ci.yml)
[![Release](https://github.com/oornnery/simple-phone/actions/workflows/release.yml/badge.svg)](https://github.com/oornnery/simple-phone/actions/workflows/release.yml)
[![License](https://img.shields.io/pypi/l/simple-phone)](https://github.com/oornnery/simple-phone/blob/main/LICENSE)

*[Português](README.pt-BR.md)*

A SIP phone for testing calls, as a command and as a Python library. PJSIP 2.18 ships compiled inside the wheel, so there is nothing to build.

## Install

Linux x86_64, Windows x64 and macOS on Apple Silicon (arm64, macOS 11 or later), Python 3.11 to 3.15 (the `stt` and `tts` extras up to 3.14: onnxruntime, which both need, has no wheels for 3.15 yet, so there they install nothing and the engines say why). On Linux the only system library it needs is ALSA, which every Linux desktop has. The macOS wheel is new: CI builds it and runs the tests on it, but the microphone and speaker have not been tried on a real Mac yet. SIP runs over UDP, TCP and TLS, with SRTP.

```bash
pip install simple-phone                  # or: uv add simple-phone
sudo apt install libasound2t64            # only if ALSA is missing (libasound2 before Ubuntu 24.04)
pip install 'simple-phone[stt,tts]'       # optional: Whisper and Piper for say() and listen()
```

Or run it without installing, with [uv](https://docs.astral.sh/uv/):

```bash
uvx simple-phone doctor --server pbx.example.com --user 1001   # REGISTER and OPTIONS
uvx simple-phone call 1002 --server pbx.example.com --user 1001
```

Check the install, and then your account:

```bash
simple-phone doctor                                       # this machine: codecs, audio devices
simple-phone doctor --server pbx.example.com --user 1001  # also REGISTER and OPTIONS
```

## Use it from the terminal

The password comes from `$SIP_PASSWORD`, or the command asks for it.

```bash
export SIP_PASSWORD=...
# Call, stay 30 s, hang up and print the report
simple-phone call 1002 --server pbx.example.com --user 1001 --duration 30
# Wait for one call and send back what it hears (echo)
simple-phone answer --server pbx.example.com --user 1002 --media echo --timeout 600
# Ring 5 s before answering, then echo after 3 s of silence
simple-phone answer --server pbx.example.com --user 1002 --answer-delay 5 --media echo --media-delay 3
# Send a 1 kHz tone, or noise as loud as speech
simple-phone call 1002 --server pbx.example.com --user 1001 --media tone --tone 1000
simple-phone call 1002 --server pbx.example.com --user 1001 --media noise
# Press keys 2 s after the answer (RFC 4733 DTMF)
simple-phone call 600 --server pbx.example.com --user 1001 --dtmf '1234#' --dtmf-delay 2
# Play a WAV (8 kHz mono) over and over, and record what comes back
simple-phone call 1002 --server pbx.example.com --user 1001 --media wav --wav prompt.wav --loop --record back.wav
# Talk: microphone and speaker
simple-phone call 1002 --server pbx.example.com --user 1001 --media mic --speaker
# Send header names in compact form (i:, f:, v:...)
simple-phone call 1002 --server pbx.example.com --user 1001 --compact-headers --trace
# Watch every SIP message and the RTP counters as they happen
simple-phone call 1002 --server pbx.example.com --user 1001 --trace --stats
# No account: dial a host directly, ping it, send it a message
simple-phone call 1002@192.0.2.10
simple-phone options pbx.example.com
simple-phone message 1002@pbx.example.com hello
# Audio devices, for --set capture_device=N
simple-phone devices
```

`call` prints the SIP status, the time to answer, and loss, jitter, RTT and MOS for each RTP stream. `call` and `answer` exit with 0 when the call was answered with audio, so they work in scripts:

```bash
simple-phone call 1002 --profile account.json --json report.json && echo "route ok"
```

Keep an account in a JSON file and pass `--profile`: examples for a PBX, a trunk, NAT and a test answerer are in [examples/accounts/](examples/accounts/) and [docs/cli.md#profiles](docs/cli.md#profiles).

All options, the report and the exit codes: [docs/cli.md](docs/cli.md).

## Use it from Python

```python
import asyncio
from simple_phone import AsyncPhone


async def main():
    async with AsyncPhone(server="pbx", user="1001", password="...") as phone:
        async with phone.call("1002") as call:
            await call.dtmf("1234#")
        print(call.trace.flow())  # ['INVITE', '100', '180', '200', 'ACK', 'BYE', '200']
        print(call.report.mos)


asyncio.run(main())
```

`Phone` is the same API without `await`:

```python
from simple_phone import Phone

with Phone(server="pbx.example.com", user="1001", password="...") as phone:
    with phone.call("1002") as call:
        call.dtmf("1234#")
```

Answer calls and react to events:

```python
from simple_phone import AsyncPhone, Call

async with AsyncPhone(server="pbx.example.com", user="1002", password="...") as phone:

    @phone.on(AsyncPhone.Incoming)
    async def incoming(event):
        await event.call.answer(media="echo")

    @phone.on(Call.Dtmf, digit="#")
    async def done(event):
        await event.call.hangup()

    await phone.serve()
```

Check a route in a test:

```python
async with phone.call("1002") as call:
    event = await call.wait_for(Call.Stats, lambda e: e.stats.rx_packets >= 100)
    assert event.stats.rx_loss_percent < 1
assert call.report.mos >= 3.8
```

The rest of the API: [docs/api.md](docs/api.md). Examples that run on one machine, without a PBX: [examples/api/](examples/api/README.md).

## What it does

- Registers an extension, or uses a trunk without registration.
- Makes and answers calls over UDP or TCP, with G.711 by default.
- Sends silence, an echo of what it hears, a WAV file or the microphone. Records what it receives.
- Sends and receives DTMF by RFC 4733, SIP INFO or in-band tones.
- Reports per call every SIP message, loss, jitter, RTT and an estimated MOS.
- Tells who answered an outgoing call: a person, an IVR, voicemail or a network announcement.
- Holds, transfers and conferences calls.
- Subscribes to presence, BLF and voicemail (MWI). Sends OPTIONS, MESSAGE and real-time text.
- Runs up to 128 calls and 64 accounts in one process, paced by `Limits`.
- Speaks and transcribes with Piper and Whisper.

## Skill for AI agents

[skills/simple-phone/](skills/simple-phone/SKILL.md) is an [Agent Skill](https://agentskills.io): it teaches an agent such as Claude Code to write simple-phone code and commands, with the API and the command reference and the gotchas of real calls. The agent loads it by itself when a task mentions SIP, VoIP, a PBX, a trunk or calls.

Install it with [`skills`](https://github.com/vercel-labs/skills), which finds it in this repository and links it to the agents you pick (Claude Code, Codex, Cursor and others):

```bash
npx skills add oornnery/simple-phone        # this project
npx skills add oornnery/simple-phone -g     # your user: every project
```

`-a claude-code` picks the agent without asking. Without Node, copy the folder yourself: `skills/simple-phone/` goes to `~/.claude/skills/` (every project) or to `.claude/skills/` in one project. In the Claude app, zip the `simple-phone` folder and upload the zip where you manage skills.

The skill writes code for the library, so install it too (`pip install simple-phone`) where that code will run.

## Docs

- [docs/cli.md](docs/cli.md): the command, its options and its report.
- [docs/api.md](docs/api.md): the Python API.
- [docs/development.md](docs/development.md): building, tests, CI and releases.
- [docs/architecture.md](docs/architecture.md): how the code is organized.
- [skills/simple-phone/](skills/simple-phone/SKILL.md): the skill that teaches an AI agent to use the library.
- [CHANGELOG.md](CHANGELOG.md): what changed in each version.

## License

GPL-2.0-or-later. PJSIP is GPL and is linked into this package, so the package carries the same license. Teluu sells a commercial PJSIP license for closed-source use.
