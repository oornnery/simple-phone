---
name: simple-phone
description: Write Python code or shell commands that make and receive SIP calls with the simple-phone library (AsyncPhone, Phone, Call, the `simple-phone` command), PJSIP compiled in. Use it whenever the task is to test a PBX, trunk or SIP route; place, answer, transfer or record calls; send or collect DTMF; classify who answered (AMD, voicemail, IVR); measure RTP quality (loss, jitter, MOS, SSRC, jitter buffer); send OPTIONS, MESSAGE or NOTIFY; build an IVR or a dialer; or automate any VoIP check in Python, even when the user only says "SIP", "VoIP", "ligação", "ramal" or "tronco" and never names the library.
---

# simple-phone

simple-phone is a SIP test phone: a Python library with an asyncio API and a command, `simple-phone`. PJSIP 2.18 is compiled into the wheel, so `pip install simple-phone` is all it needs (Linux x86_64, Windows x64 and macOS arm64, Python 3.11 to 3.15; on Linux, ALSA). It is GPL-2.0-or-later.

Pick the tool by the job:

- **A one-off check** (does this route work, does the PBX answer, what is the MOS): the command. `simple-phone call`, `answer`, `options`, `doctor`. It exits 0 when a call was answered with audio, so it works in scripts and CI. Read `references/cli.md` for every option.
- **Anything with logic** (react to events, loops, assertions, an IVR, many calls): the Python API. Read `references/api.md` for every method, event and field.

Read the reference before you use a method or option this page does not show: the names are exact, and a guessed one fails.

## The model in five lines

- `AsyncPhone` is one SIP account on one PJSIP endpoint. `async with phone:` starts PJSIP and registers (or raises `RegistrationFailed`); leaving it hangs up every call, unregisters and stops.
- `Phone` is the same API without `await`, for scripts and notebooks.
- One phone per process: PJSIP is a native singleton, and a second open `AsyncPhone` or `Phone` raises. More accounts go on the same phone with `phone.account(...)`; more endpoints need more processes. `await account.close()` removes one account and leaves the rest running. Only the account of the phone itself cannot: when accounts come and go, open `AsyncPhone()` without `server` and `user` and take every account from `phone.account(server=..., user=...)`.
- A `Call` comes from `phone.dial()`, `phone.call()`, `phone.incoming()`, an `Incoming` event, or a `Transferred` event (the call a transfer started on this phone; `event.origin` is the call it came from).
- Everything that happens is a typed event (a dataclass): handle it with `@phone.on(Type, field=value)`, stream it with `async for e in phone.events(Type)` / `call.events(Type)`, or wait for one with `call.wait_for(Type, predicate, timeout=...)`.
- After the call, `call.report` holds the result: `answered`, `code`, `connected_seconds`, `pdd_seconds`, `ended_by` (`local`, `remote`, `network`), `end_reason`, `mos`, `stats`, `amd`, and everything else in `report.raw`. `report.to_json()` writes it; `report.stats.metrics` says which side measured each value.

## Core patterns

A call that must be answered, hung up when the block ends:

```python
import asyncio
from simple_phone import AsyncPhone, CallFailed


async def main():
    async with AsyncPhone(
        server="pbx.example.com", user="1001", password="..."
    ) as phone:
        try:
            async with phone.call("1002") as call:  # answered here, or CallFailed
                await call.dtmf("1234#")
                await asyncio.sleep(5)
        except CallFailed as error:
            print("not answered:", error.code, error.reason)  # 486, 404, 408...
            return
        report = call.report
        print(report.code, report.connected_seconds, report.mos)


asyncio.run(main())
```

Each step by hand, when you need to look at the call while it rings:

```python
call = await phone.dial("1002")  # returns while it rings
await call.answered(timeout=30)  # CallFailed or WaitTimeout
report = await call.hangup()
```

Answering:

```python
@phone.on(AsyncPhone.Incoming)
async def answer(event):
    await event.call.answer(media="echo")  # or answer(183) for early media, reject(486)


await phone.serve()  # keep handling until cancelled
# or one call at a time:
call = await phone.incoming(timeout=60)
```

Many calls at once, within limits (SIPp's `-l` and `-r`):

```python
from simple_phone import Limits

phone = AsyncPhone(..., limits=Limits(max_calls=10, calls_per_second=2))
# slots of its own, inside the 10 of the phone
trunk = await phone.account(user="2001", limits=Limits(max_calls=2))
results = await phone.dial_all(targets, handler)  # [(target, result or exception)]
```

Without `await` (a notebook, a plain script):

```python
from simple_phone import Phone

with Phone(server="pbx.example.com", user="1001", password="...") as phone:
    with phone.call("1002") as call:
        call.dtmf("1#")
    print(call.report.mos)
```

## Testing without a PBX

Two accounts on one endpoint can call each other, with no server and no registration. This is the way to try code, write tests and reproduce problems on one machine; every example in the repository works like this:

```python
async with AsyncPhone(server="127.0.0.1", user="1001", register=False) as phone:
    far = await phone.account(user="1002")  # same endpoint, its own RTP ports

    @far.on(AsyncPhone.Incoming)
    async def answer(event):
        await event.call.answer(media="echo")

    async with phone.call(far.uri) as call:  # dial far.uri, not "1002"
        ...
```

Use `phone.account(...)`, not a second `AsyncPhone`. Dial `far.uri`, which carries the port; a bare number would go to `server`.

From the command, the two sides are two processes, so the second needs its own SIP and RTP ports:

```bash
simple-phone answer --profile examples/accounts/local-b.json --local-port 5080 --rtp-port 41000 --media echo --timeout 60
simple-phone call sip:1002@127.0.0.1:5080 --profile examples/accounts/local.json --duration 5 --dtmf '12#'
```

## Settings that matter most

Keyword arguments of `AsyncPhone` are the fields of `Settings`. The password is always the `password=` argument (or `$SIP_PASSWORD` with `AsyncPhone.from_profile("account.json")`; `.toml` profiles work too); never put it in a profile file or in code you commit.

| Setting | Use |
|---|---|
| `server`, `user`, `port`, `domain`, `proxy`, `auth_user` | Where and as whom to register; dialed numbers go there too |
| `register=False` | A trunk authenticated by IP, or local accounts |
| `transport` | `udp` (default), `tcp`, `tls` with `port=5061`; each account has its own. A self-signed PBX needs `tls_ca_file` |
| `local_port`, `rtp_port` | SIP port (5070) and the first RTP port (40000), with `rtp_range` (100) after it: raise that for more than 50 calls on one account; each extra account takes the next free SIP port |
| `media` + `wav` | What a call sends: `silent` (default), `echo`, `wav`, `mic` |
| `record`, `speaker` | Save received audio to a WAV; play it on the sound card |
| `codec` | `auto`, or a list such as `G722,PCMU`, for each account; `phone.dial(target, codec="PCMA")` (also `call()`, `dial_all()`) for one call |
| `amd` | Classify who answered outgoing calls (on by default) |
| `stun_servers`, `public_address`, `ice`, `srtp` | NAT and media security |
| `user_agent` | `User-Agent` header on every request; none by default |
| `display_name`, `register_expires`, `register_headers` | Caller name; REGISTER `Expires`; headers on REGISTER only |
| `rx_drop_pct`, `tx_drop_pct` | Simulated RTP loss, to test MOS and jitter buffers on localhost |
| `capture_rtp` | Keeps every RTP/RTCP packet in `call.rtp` (in memory; decrypted with SRTP); `call.trace.save("call.pcapng", rtp=call.rtp)` writes SIP and audio in one capture |
| `ptime`, `vad`, `hold_type`, `rtcp_mux`, `rtcp_xr`, `qos` | Trunk compatibility; `rtcp_xr` adds `xr`/`peer_xr` to `streams` |
| `sip_t1_ms`, `sip_timeout_ms` | SIP timers: a short timeout makes a dead target fail fast with 408 |

## Media, DTMF and quality

```python
await call.send("wav", "prompt.wav", loop=True)  # also "silent", "echo", "mic"
await call.play("beep.wav")  # over what is being sent
await phone.play("ring.wav")  # on the local speaker, until it has played
async with phone.playing(
    "ring.wav", loop=True
) as ring:  # during the block; also call.playing()
    ring.pause()  # and resume(): no await, any thread; `await ring.wait()` for the end
async with call.playing(
    "prompt.wav", start=12.5
) as prompt:  # from 12.5 s into the file
    seconds = prompt.position()  # no await; right to about 0.1 s; stands still on hold
async with call.recording("part.wav", mix="both"):  # complete after the block
    ...
async with phone.recording("mic.wav") as microphone:  # the microphone, without a call
    level = await microphone.level()  # 0-100, for a meter
async with await phone.account(user="1002") as far:  # closed after the block
    ...
await call.record("in.wav")  # received audio; mix="both" or "stereo" adds what we send
await call.dtmf("123#", method="rfc4733")  # or "info", "inband"
digits = await call.gather(length=4, timeout=10)  # DTMF received
async for frame in call.audio():
    ...  # received PCM, 20 ms frames
levels = await call.levels()  # {"rx": 0-100, "tx": 0-100}
ms = await call.round_trip()  # audio delay there and back, if the far end echoes
async for stats in call.stats():
    ...  # codec, loss, jitter, RTT, MOS each second
```

Test audio comes from `simple_phone.media`: `tone(hz, seconds)`, `noise(seconds)` (as loud as speech, so AMD and `listen()` take it for a voice), `silence(seconds)`, and `save_wav(path, pcm)`. Everything is 16-bit mono PCM at 8 kHz.

The report has more than `stats`: `report.raw["streams"]` lists each RTP stream with SSRCs, the peer's CNAME, payload types (audio and telephone-event), SDP direction, ptime, the RTCP and real source addresses, the full jitter buffer, IPDV and RTT; `report.raw["dtmf_received"]` and `["dtmf_sent"]` give each digit's time, method and duration (live: `Call.Dtmf` when a digit starts, `Call.DtmfEnded` with its duration, `Call.DtmfSent` per digit sent). The field list is in `references/api.md`. A value of `None` means no sample, not zero.

## Who answered (AMD)

```python
amd = await call.amd(
    timeout=10
)  # .result: human, machine, voicemail, sit, silence, unsure, ivr
```

`silence` is provisional: many IVRs answer mute and speak later. Pass `settle=` to keep listening, and `transcribe=8` (with an STT on the phone) to judge the words too; it is costly, so only when sound alone is not enough. `simple-phone amd recording.wav` replays a recording offline to tune the `amd_*` limits.

## Outside a call

```python
response = await phone.options("sip:1002@pbx.example.com")  # .code, .reason
await phone.message("1002", "hello")
await phone.request("NOTIFY", "1002", body, headers={"Event": "..."})
await phone.subscribe("1002")  # Presence events; dialog=True for BLF
await phone.set_presence(True, activity="busy")  # or "away"; Presence.activity there
# Settings(publish=True) also sends it to the server (PUBLISH); PublishFailed if refused
```

## Things that surprise people

- **Out-of-dialog requests go without credentials.** OPTIONS, MESSAGE and NOTIFY from `phone.request()` are not authenticated, so a PBX that challenges them answers 401. That is PJSUA, not a bug in your code.
- **A REGISTER 401 or 407 that reaches you is final.** PJSUA already answered the challenge: the password or `auth_user` is wrong.
- **`ANSWERED` does not mean audible.** RTP can carry silence. To prove audio both ways, run `simple-phone answer --media echo` on one side and send a WAV with `--record back.wav` from the other.
- **`hold()` and `unhold()` wait for the re-INVITE answer.** Await one before the other.
- **The trace of a call you hung up is complete a moment later.** PJSIP ends the call first and sends the last messages (a `CANCEL`, its `487` and `ACK`) afterwards: `await asyncio.sleep(0.2)` before `call.trace.save()` or a check of `trace.flow()`.
- **Some settings belong to the process, not the account:** `user_agent`, `compact_headers`, `qos`, `ptime`, `vad`, the jitter buffer, `rx_drop_pct`/`tx_drop_pct` and the `sip_*_ms` timers. Every account of the phone shares them, and `phone.account()` with a different value raises `ValueError` ("shared by all accounts, set on the phone"). Simulated loss therefore drops packets on both local accounts.
- **Each account has its own SIP port**, the next free one after the first account's `local_port`. A call to a number no account has (a DID the PBX puts in To) goes to the account whose port it reached, so open every account's port in the firewall.
- **RTCP-XR is slow to arrive:** with `rtcp_xr=True`, PJSIP sends its first XR report 10 to 25 s into the call, so `xr`/`peer_xr` stay `None` in shorter calls. R factor and MOS in it are `None`: PJSIP does not compute them; use `mos_estimated`.
- **One subscription per buddy:** presence or dialog (BLF), not both.
- **`wait_for` raises `CallFailed` if the call ends first**, and `WaitTimeout` on timeout. Catch them where a missing event is an expected outcome.
- **Handlers can be plain functions or `async def`.** An exception in one is logged and kept in `phone.errors`; it does not stop the phone. Check `phone.errors` in tests.
- **Cancelling is safe.** Cancel the task inside `dial`, `call`, `answer`, `play` or `hangup` (or use `asyncio.timeout()`): no call, player or slot is left behind, and a cancelled `hangup()` still hangs up.
- **Settings are read at fixed moments.** `await phone.configure(media=...)` changes what the next call reads (media, wav, speaker, record, codec, amd, text), and moves the calls in progress to another `capture_device` or `playback_device`; account fields need `account.close()` and `phone.account()` again; process fields (codec, transport, timers) need the phone reopened. The table is in [references/api.md](references/api.md).
- **No sound card (CI, containers):** use `media="silent"`, `"echo"` or `"wav"`, never `"mic"` or `speaker`.
- **Raw PJSUA2** is available as `from simple_phone import pjsua2 as pj`, but stay on the API unless a feature is missing: PJSUA2 objects must be touched only from the engine thread, and a wrong lifetime crashes the process.

## When something fails

Catch by kind, never by message: every error is a `PhoneError` with a stable `kind` and, when PJSIP raised it, `native.status`. `PortInUse`, `TransportError` (e.g. TLS missing from the build), `AuthFailed` (REGISTER 401/403/407), `DeviceError`, `CapacityError`, `CallEnded` (an action on a finished call), `CallFailed`, `WaitTimeout`. `await phone.capabilities()` tells TLS, SRTP, video, codecs and limits before you try. The table is in [references/api.md](references/api.md).

1. Run `simple-phone doctor --server ... --user ...`: versions, codecs, audio devices, NAT, REGISTER and an OPTIONS ping, in one go.
2. Add `--trace` (every SIP message) and `--stats` (RTP counters as they happen) to the failing `call`, or in Python read `call.trace.flow()` (`['INVITE', '100', '180', '200', 'ACK', ...]`) and `call.history`. `call.trace.save("call.txt")` (or `.pcapng`, rebuilt from the log; CLI `--save-trace`) gives a file to hand over, without passwords.
3. One-way audio: compare `remote_rtp` (from the SDP) with `source_rtp` (where packets really come from) in `report.raw["streams"]`. A difference means NAT; try `stun_servers` or `public_address`, or turn off `contact_rewrite`/`via_rewrite` to see what the SBC does without PJSUA's rewrites.
4. A dead target takes 32 s to fail with 408. Lower `sip_timeout_ms` (and `sip_t1_ms`) to fail fast.

## References

- `references/api.md`: the whole Python API (settings, methods, events with their fields, media, report fields).
- `references/cli.md`: every command and option, the report, exit codes, profiles, AMD tuning.
