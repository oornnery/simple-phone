# Python API

*[Português](api.pt-BR.md)*

```python
from simple_phone import AsyncPhone, Call, Phone, Settings, Limits, Timeouts
from simple_phone import PhoneError, CallFailed, WaitTimeout, RegistrationFailed
```

`AsyncPhone` is one SIP account. `Phone` has the same methods without `await`, on a loop in its own thread. A `Call` comes from `phone.dial()`, `phone.call()`, `phone.incoming()`, an `Incoming` event or a `Transferred` event.

## A phone

```python
phone = AsyncPhone(server="pbx.example.com", user="1001", password="...")
async with phone:  # starts PJSIP and registers; raises RegistrationFailed
    ...  # leaving the block hangs up, unregisters and stops
```

The keyword arguments are the fields of `Settings`. You can also pass a `Settings` object, or load a JSON or TOML file with the same fields:

```python
phone = AsyncPhone(Settings(server="pbx.example.com", user="1001"), password="...")
phone = AsyncPhone.from_profile("account.json")  # password from $SIP_PASSWORD
```

The most used settings:

| Setting | Meaning | Default |
|---|---|---|
| `server`, `user` | Registrar and extension | required |
| `port`, `domain`, `proxy`, `auth_user` | Port of `server`, identity domain, outbound proxy, Digest login. Calls, messages and subscriptions go to `server:port` over `transport`, as the REGISTER does, or through `proxy`. A URI with another host or port goes straight there, unless there is a `proxy` | 5060, `server`, none, `user` |
| `register` | Send REGISTER. `False` for a trunk, or for calls between local accounts | `True` |
| `transport` | `udp`, `tcp`, `tls`, for each account. See [TLS](#tls) | `udp` |
| `tls_ca_file`, `tls_verify`, `tls_cert_file`, `tls_key_file` | Who signs the server's certificate; whether to check it; the certificate and key we present (PEM) | the system's, `True`, none |
| `local_port`, `rtp_port`, `rtp_range` | Local SIP port; first RTP port and how many follow it. A call takes two, so 100 is about 50 calls on one account | 5070, 40000, 100 |
| `media`, `wav`, `wav_loop` | What a call sends: `silent`, `echo`, `wav`, `mic` | `silent` |
| `speaker`, `record`, `record_mix` | Play received audio; record the call to a WAV, keeping `received` audio, `both` sides mixed, or `stereo` (left received, right sent) | off, off, `received` |
| `codec` | `auto` (PCMA, PCMU), or names such as `G722,PCMU`, in order of preference. Each account offers and accepts only its own | `auto` |
| `amd` | Classify who answers outgoing calls | `True` |
| `amd_initial_silence_ms`, `amd_greeting_ms`, `amd_after_greeting_silence_ms`, `amd_total_ms`, `amd_voice_rms`, `amd_max_words` | AMD limits; see [docs/cli.md](cli.md#who-answered-amd) | 2500, 2000, 800, 5000, 400, 6 |
| `srtp`, `ice`, `stun_servers`, `public_address` | Media security and NAT | off |
| `prack`, `session_timer` | 100rel and RFC 4028: `off`, `optional`, ... | `off` |
| `text`, `mwi` | Offer real-time text; subscribe to voicemail status | `False` |
| `publish` | Send to the server, with PUBLISH (RFC 3903), what `set_presence()` says, once the account is registered, and again after it registers anew. It goes where calls do. Without it, only who subscribes to this account directly sees it | `False` |
| `follow_redirects`, `accept_transfers` | Follow a 3xx; accept a REFER | `False`, `True` |
| `compact_headers` | Send header names in compact form (`i:`, `f:`, `v:`...). Applies to every account of the process | `False` |
| `user_agent` | `User-Agent` header on every request (REGISTER, INVITE...). Applies to every account of the process | none: PJSUA2 sends no `User-Agent` |
| `display_name` | Name in `From` and `Contact`: `"Name" <sip:...>` | none |
| `register_expires`, `register_retry`, `register_headers` | `Expires` asked in REGISTER; seconds before retrying a failed one (0: never); headers added to REGISTER only | 300, 300, none |
| `keepalive`, `contact_rewrite`, `via_rewrite`, `sdp_nat_rewrite` | UDP keep-alive to the registrar in seconds (0: off); rewrite Contact, Via and the SDP address to the one the registrar saw. Turn the rewrites off to see what a SBC does without them | 15, `True`, `True`, `False` |
| `session_expires` | `Session-Expires` in seconds, with `session_timer` on: 0 or at least 90 | 0 (PJSUA's 1800) |
| `hold_type` | `rfc3264` (`a=sendonly`) or `rfc2543` (`c=0.0.0.0`, for old PBXs) | `rfc3264` |
| `rtcp_mux`, `rtcp_xr` | RTP and RTCP on one port (RFC 5761); send RTCP-XR VoIP metrics (RFC 3611), read back in `streams` | `False` |
| `capture_rtp` | Keep a copy of each RTP and RTCP packet of a call, in `call.rtp`: see [Evidence](#evidence) | `False` |
| `qos` | DSCP marks: SIP as signalling (CS3), RTP as voice (EF). Process-wide | `False` |
| `ptime`, `vad` | Milliseconds of audio per RTP packet (0: the codec's 20); silence suppression. Process-wide | 0, `False` |
| `jb_init_ms`, `jb_max_ms` | Jitter buffer initial and maximum delay (-1: PJSUA's). Process-wide | -1 |
| `rx_drop_pct`, `tx_drop_pct` | Drop this percentage of received or sent RTP: packet loss without `netem`. Process-wide | 0 |
| `sip_t1_ms`, `sip_t2_ms`, `sip_t4_ms`, `sip_timeout_ms` | SIP transaction timers (RFC 3261) and the wait before a request fails with 408. Process-wide | 500, 4000, 5000, 32000 |

`await phone.account(user="1002", password=...)` adds another account on the same endpoint. It keeps this phone's settings except the ones you pass, such as another `transport` or `codec`, and takes the next free SIP port (5071 after 5070) and RTP ports above the accounts already open. An incoming request whose To or Request-URI user matches no account, such as a DID a PBX puts there, goes to the account that owns the SIP port it reached; with one shared port it would always go to the first account. Open firewalls for every account's port. It also takes a JSON or TOML profile path or a `Settings`. With `register=False`, two accounts can call each other at `phone.uri`, with no server. `async with await phone.account(...) as account:` closes the account after the block, and `await account.close()` does it by hand. Closing removes that account alone: its calls end, it unregisters and its SIP port is free again, while the other accounts and their calls go on. After an unregister or a call PJSIP keeps the port for about 5 s; an account opened on it meanwhile takes the next one, which `account.settings.local_port` tells. `phone.account()` with the id of an account still closing waits for that close, then opens it again. The first phone closes everything.

An application whose accounts come and go opens the phone without `server` and `user`. It is then no account, only PJSIP and the settings every account shares (log level, STUN, echo canceller, devices, see the last row of the table below), so any account closes and opens again without the others noticing:

```python
async with AsyncPhone(stun_servers=("stun.example.com",)) as phone:
    sales = await phone.account(server="pbx.example.com", user="1001", password="...")
    trunk = await phone.account(server="10.0.0.5", user="2001", password="...")
    await sales.close()  # calls on the trunk go on
    sales = await phone.account(server="pbx.example.com", user="1005", password="...")
```

Calls, `register()`, presence and requests belong to the accounts; on that phone they raise `PhoneError`. `play()`, `configure()` for the devices, `devices()`, `capabilities()` and `nat_type()` are its own.

`Limits(max_calls=4, calls_per_second=None)` paces outgoing calls: `dial()` waits for a free slot and raises `PoolTimeout` after `Timeouts.pool` seconds. They count the calls of every account together. `phone.account(..., limits=Limits(max_calls=2))` gives that account slots and pacing of its own, inside the phone's, for a trunk that takes two calls. `Timeouts(register=30, setup=30, pool=30, request=10)` sets the default waits.

### When a setting takes effect

Changing `phone.settings` by hand changes nothing. Each setting is read at one of four moments:

| When | Settings | How to change it |
|---|---|---|
| During a call | `media`, `wav`, `wav_loop` | `await call.send(media, wav, loop=...)` |
| | `speaker` | `await call.speaker(True)` |
| | `record`, `record_mix` | `await call.record(path, mix=...)` |
| | `capture_device`, `playback_device` | `await phone.configure(playback_device=...)`: at once, for every account |
| | `amd_initial_silence_ms`, `amd_greeting_ms`, `amd_after_greeting_silence_ms`, `amd_total_ms`, `amd_voice_rms`, `amd_max_words` | `await call.amd(amd_greeting_ms=...)`, for the decisions still to come |
| From the next call | Those above, and `codec`, `amd`, `text`, `follow_redirects`, `accept_transfers`, `capture_rtp` | `await phone.configure(media="echo", ...)`, for that account. A ringing call also takes `media`, `wav`, `speaker`, `record` and `record_mix` in `call.answer(...)` |
| When the account opens | `server`, `user`, `port`, `auth_user`, `domain`, `proxy`, `account_id`, `display_name`, `register`, `auto_register`, `register_expires`, `register_retry`, `register_headers`, `transport`, `bind_address`, `public_address`, `tls_ca_file`, `tls_verify`, `tls_cert_file`, `tls_key_file`, `local_port`, `rtp_port`, `rtp_range`, `keepalive`, `contact_rewrite`, `via_rewrite`, `sdp_nat_rewrite`, `ice`, `turn_server`, `turn_user`, `turn_password`, `srtp`, `rtcp_mux`, `rtcp_xr`, `prack`, `session_timer`, `session_expires`, `hold_type`, `mwi`, `publish` | `await account.close()`, then `await phone.account(...)` with the new values. Its calls end; the other accounts go on. The account of the phone itself needs the phone opened again, unless it was opened without one. `register()` and `unregister()` work at any time |
| When the phone opens | `stun_servers`, `qos`, `ec_tail`, `ptime`, `vad`, `jb_init_ms`, `jb_max_ms`, `rx_drop_pct`, `tx_drop_pct`, `sip_t1_ms`, `sip_t2_ms`, `sip_t4_ms`, `sip_timeout_ms`, `compact_headers`, `user_agent`, `log_level`, `stats_interval`, `max_calls` | Leave the `async with` block and open the phone again: every call and account ends. They belong to the process, so every account shares the first phone's values, and an account that asks for another value is refused |

### TLS

```python
phone = AsyncPhone(server="pbx.example.com", port=5061, user="1001", transport="tls")
async with phone:
    lab = await phone.account(server="10.0.0.5", user="2001")  # tls too
    udp = await phone.account(user="3001", port=5060, transport="udp")
```

TLS 1.2 or 1.3. The server's certificate must match `server` and come from an authority the machine trusts; otherwise the call or the REGISTER fails with 503 and `PJSIP_TLS_ECERTVERIF`. For a PBX that signs its own, pass its certificate in `tls_ca_file`. `tls_verify=False` accepts any certificate, so anyone in the middle can read the calls: keep it for a lab.

`srtp="mandatory"` needs TLS, because the keys travel in the SDP. `tls_cert_file` and `tls_key_file` are for a server that asks for a client certificate, and for calls that reach this phone directly.

On Windows, TLS is the system's own: it checks against the Windows certificate store, so install the PBX's certificate there. The three file settings raise `ValueError`.

An account sends everything over its own transport. Dialling an address that asks for another one (`;transport=tcp` from a UDP account) raises `TransportError`.

## Calls

```python
async with phone.call("1002", headers={"X-Test": "1"}) as call:
    ...  # answered here; hung up when the block ends
```

`phone.call()` raises `CallFailed` when the call is not answered. The exception carries `code` and `reason` (486, 404...). To drive each step yourself:

```python
call = await phone.dial("1002")  # returns while it rings
await call.answered(timeout=30)  # or CallFailed, or WaitTimeout
report = await call.hangup()
```

`dial()`, `call()` and `dial_all()` take `codec=`, for that call only, in place of `Settings.codec`: `await phone.dial("1002", codec="G722,PCMA")`. A name this build does not have raises `ValueError` before the INVITE.

Incoming calls arrive as events, or one at a time:

```python
call = await phone.incoming(timeout=60)
await call.answer(media="echo")  # or call.reject(486)
```

A transfer starts a new call on the phones it moves: the one that got the REFER dials the target, and the target gets a call that replaces the one it had. Each arrives as `AsyncPhone.Transferred`, with the new `call` and the `origin` it came from:

```python
@phone.on(AsyncPhone.Transferred)
async def moved(event):
    print(event.origin, "->", event.call, event.call.incoming)
```

The incoming one is already answered: do not call `answer()` on it.

`await phone.dial_all(targets, handler)` dials many targets within the `Limits`, runs `await handler(call)` on each, and returns `[(target, result)]`. A target that fails has its exception as the result.

What a call can do:

| Method | What it does |
|---|---|
| `answer(code=200, **media)` | Answer. `answer(183)` starts early media. `media="echo"`, `record="in.wav"` apply to this call |
| `reject(code=486)`, `hangup()` | Refuse; hang up and return the report |
| `dtmf(digits, method="rfc4733")` | Send DTMF. Methods: `rfc4733`, `info`, `inband`. Returns at once; the digits go out one after the other, and a hang-up drops the ones left. A hold by either end drops the `rfc4733` ones too; `inband` ones wait for it to end. RTP events replace the audio, so `rfc4733` and `inband` digits wait for each other; one that waited and is then refused comes as `AsyncPhone.Warning` |
| `gather(length=None, timeout=5, finish_on="#")` | Collect DTMF received |
| `hold()`, `unhold()` | Return when the re-INVITE is answered. They wait behind another one under way, and try again after up to 4 s when both ends sent one at once (491) |
| `transfer(target)`, `attended_transfer(other)` | REFER; progress arrives as `Call.TransferStatus` |
| `conference(other)` | Mix the audio of two calls |
| `mute()`, `gain(microphone, speaker)` | Levels |
| `levels()` | Audio level now, 0 to 100: `rx` from the far end, `tx` sent to it. Poll it for a VU meter |
| `request(method, body)`, `message(text)`, `update()` | In-dialog INFO, MESSAGE, UPDATE |
| `send_text(text)` | Real-time text (RFC 4103); needs `Settings(text=True)` on both sides |
| `amd(timeout=10, settle=0, transcribe=0, **limits)` | Who answered: `human`, `machine`, `voicemail`, `sit`, `silence`, `unsure`, `ivr`. `settle` keeps listening for a later decision (a beep, SIT, or a voice after `silence`). `transcribe=8` also judges 8 s of words with the phone's STT (off by default: costly). `limits` are `amd_*` settings for this call only |
| `dump()` | PJSUA's text dump of the call |

What a call knows:

| Attribute | Contents |
|---|---|
| `state`, `code`, `reason` | Current state (`CALLING`, `EARLY`, `CONFIRMED`, `DISCONNECTED`...) and last SIP status |
| `trace`, `trace.flow()` | Every SIP message; `['INVITE', '100', '180', '200', 'ACK', ...]` |
| `rtp` | The RTP and RTCP packets so far, with `capture_rtp` |
| `trace.ladder()`, `trace.text()`, `trace.save(path)` | One line a message; the messages in full; a file of it. See [Evidence](#evidence) |
| `history`, `response` | Responses to our INVITE; the final one |
| `report` | After the call: `answered`, `code`, `connected_seconds`, `pdd_seconds`, `ended_by`, `end_reason`, `mos`, `stats`, `amd`, and everything in `raw`. See [The report](#the-report) |
| `duration` | Seconds connected so far |
| `dtmf_sent`, `dtmf_received`, `text_received`, `transcript` | What arrived |
| `timeline` | Every event of the call, in order |

## Events

Events are dataclasses with `at`, `phone` and `call`. Three ways to use them:

```python
@phone.on(Call.Dtmf, digit="#")  # a handler, with an optional filter
async def done(event):
    await event.call.hangup()


async for event in call.events(Call.Sip):  # a stream (also phone.events())
    print(event.message.first_line)

event = await call.wait_for(Call.Sip, lambda e: e.message.code == 183, timeout=10)
```

`wait_for` raises `CallFailed` if the call ends first and `WaitTimeout` on timeout. Handlers can be plain functions or `async def`; an exception in one is logged and kept in `phone.errors`.

| Call event | Fields |
|---|---|
| `Call.StateChanged` | `state`, `code`, `reason` |
| `Call.Answered`, `Call.Ended` | `Ended.report` |
| `Call.Sip` | `message`: `method`, `code`, `headers`, `raw`, `direction` |
| `Call.Rtp` | With `capture_rtp`: `packets`, the ones since the last event. Every `stats_interval`, and once more at the end |
| `Call.Dtmf` | A digit received, when it starts: `digit`, `method` (`rfc4733` or `info`; tones inside the audio are not detected) |
| `Call.DtmfEnded` | The same digit, when it ends: `digit`, `method`, `duration_ms` (`None` when the far end does not say it or its end was lost) |
| `Call.DtmfSent` | Each digit sent, when it starts to go out: `digit`, `method`, `duration_ms` |
| `Call.Stats` | `stats`: `codec`, `rx_packets`, `rx_loss_percent`, `jitter_ms`, `rtt_ms`, `mos` |
| `Call.Amd` | `amd.result`, `amd.reason`, `amd.leading_silence_ms` |
| `Call.MediaChanged` | `status`, `held` |
| `Call.Transaction` | `method`, `code`, `reason`, `request_id` of an in-dialog request |
| `Call.TransferStatus`, `Call.TransferRequest` | `code`, `reason`, `final`, `success`; `target`, `accepted` |
| `Call.Redirected`, `Call.Reinvite` | `target`, `followed`; `has_offer` |
| `Call.Message`, `Call.Text` | `body`; `text` |

| Phone event | Fields |
|---|---|
| `AsyncPhone.Incoming` | `call`, `remote_uri` |
| `AsyncPhone.Transferred` | `call` (the call a transfer started), `origin` (the call it came from), `incoming` |
| `AsyncPhone.Registration` | `code`, `reason`, `active`, `expires` (seconds granted) |
| `AsyncPhone.Sip` | `message`, for REGISTER, OPTIONS and others outside a call |
| `AsyncPhone.Message`, `AsyncPhone.Typing` | `from_uri`, `body`; `from_uri`, `typing` |
| `AsyncPhone.Presence`, `AsyncPhone.DialogState` | `uri`, `online`, `note`, `activity` (`"away"`, `"busy"` or `None`); `uri`, `state` |
| `AsyncPhone.Mwi` | `waiting`, `body` |
| `AsyncPhone.PublishFailed` | The server refuses `Settings.publish`: `code` (405, 489...), `reason`. Comes once, until a PUBLISH works; each REGISTER tries again |
| `AsyncPhone.Rejected` | `code`, `reason`, `remote_uri` of an INVITE refused before it became a call |
| `AsyncPhone.Response`, `AsyncPhone.Nat` | Results of `request()` and `nat_type()` |
| `AsyncPhone.DeviceLost` | `direction` (`capture`, `playback`), `reason`: the sound card failed; see [Sound devices](#sound-devices) |
| `AsyncPhone.Warning`, `AsyncPhone.Log` | `text` |

`Phone.<Name>` is the same type as `AsyncPhone.<Name>`. To add events of your own, subclass `CallEvent` and call `call.emit(event)`.

## Outside a call

```python
response = await phone.options("sip:1002@pbx.example.com")  # .code, .reason
await phone.message("1002", "hello")
await phone.request("NOTIFY", "1002", body, headers={"Event": "..."})
```

PJSUA sends these without credentials, so a PBX that challenges them answers 401.

Each request gets its own response, matched by `request_id`, even with several of the same method in flight. A response that arrives after its request timed out is dropped; it does not answer the next one. The same holds for `call.request()`.

```python
await phone.subscribe("1002")  # Presence events
await phone.subscribe("1003", dialog=True)  # DialogState events (BLF) instead
await phone.set_presence(True, "at my desk")
await phone.set_presence(True, activity="busy")  # or "away"; Presence.activity there
await phone.typing("1002")

await phone.register()
await phone.unregister()
nat = await phone.nat_type()  # needs stun_servers
await phone.ip_changed()  # after a network change
await phone.configure(media="echo")  # default for the next calls
```

## Media

```python
await call.send("echo")  # also "silent", "mic"
await call.send("wav", "notice.wav", loop=True)
await call.play("beep.wav")  # over what is being sent; returns when done
await call.record("in.wav")  # what is received; record(None) stops
await call.record("both.wav", mix="both")  # or "stereo": left received, right sent
await call.speaker()  # play received audio on the sound card

await phone.play("key.wav")  # on this phone's speaker, no call needed

async with phone.playing("ring.wav", loop=True) as ring:  # plays during the block
    ring.pause()  # keeps its place in the file
    ring.resume()  # plain methods, from any thread
    await call.answered()
# out of the block the sound has stopped, also after an error

async with call.playing("music.wav") as music:  # the same, sent to the far end
    await music.wait()  # until it has played, or the call ends

async with call.playing("prompt.wav", start=12.5) as prompt:  # from 12.5 s in
    seconds = prompt.position()  # where in the file it is now, to about 0.1 s

async with call.recording("part.wav", mix="both"):  # record() for a block
    ...  # after it the file is complete

async with phone.recording("mic.wav") as microphone:  # the microphone, no call needed
    level = await microphone.level()  # 0 to 100, for a meter

async for frame in call.audio():  # received audio: 20 ms, 8 kHz, 16-bit mono
    ...
stream = await call.stream(rate=16000)  # audio from Python
stream.write(pcm)

async for stats in call.stats():  # RTP statistics, once a second
    ...
ms = await call.round_trip()  # delay of the audio, there and back, against an echo
```

A hold stops the call's audio, and everything that was connected to it comes back with it: what the call sends, the speaker, the recording, the streams and `call.audio()`. A sound of `call.playing()` waits during the hold, as if paused, and goes on from the same place; its `position()` stands still meanwhile.

`call.round_trip(timeout=3.0)` tells how many milliseconds the audio takes to go and come back when the other end echoes it: an echo extension of the PBX, or an account with `media="echo"`. It sends a tone of 0.2 s over what the call is sending and looks for it in what arrives; louder audio over the tone hides it. The time includes the network, the jitter buffers of both ends and what the PBX does with the audio, which the `rtt_ms` of the statistics (network only, from RTCP) does not show. Without an echo in time it raises `WaitTimeout`. Wait for the greeting of the extension to finish before measuring.

### Sound devices

`await phone.devices()` lists them, and `await phone.configure(capture_device=1, playback_device=2)` chooses, by `id`. There is one sound card per process, so the choice is every account's, and it applies at once: calls in progress move to the new device and their RTP does not stop. A device that does not exist or does not open raises an error, and the old one stays.

`phone.recording(path)` records the `capture_device` to a WAV (16 kHz, mono) without a call. If the card does not open it raises `DeviceError` and does not touch the file.

When the card fails during a call (a USB headset is unplugged), the phone emits `AsyncPhone.DeviceLost` on the first account and goes on without it: calls stay up, they send silence in place of the microphone, and recordings continue. Nothing is reopened on its own. Call `devices()` for the new list (the ids can change) and `configure()` to choose again. PJSIP reports the failure on Linux (ALSA), macOS and Windows (WMME).

### The report

`call.report`, after the call:

| Field | What |
|---|---|
| `answered`, `code`, `reason` | Whether it was answered; the last SIP status |
| `pdd_seconds` | Post-dial delay: from the INVITE to the first ringing (or to the answer, if it never rang). `None` for incoming calls and when nothing rang |
| `answer_time_seconds`, `connected_seconds` | From the INVITE to the answer; from the answer to the end |
| `ended_by` | `local`, `remote`, or `network` when no one did |
| `end_reason` | `hangup`, `cancelled` (the caller gave up before the answer), `rejected`, `timeout` (no response), `transport` (could not send) |
| `end_cause` | The far end's `Reason` header, e.g. `Q.850;cause=16`, or `None` |
| `mos`, `stats`, `amd` | Quality, RTP counters, who answered |

`report.stats.metrics` names each measure with its `value`, `unit` and `source`: `local` was measured here, `remote` is what the far end says in its RTCP (loss and jitter of what we sent). A `value` of `None` means no sample, never zero. `report.to_json()` writes all of it, with `raw`; `report.to_dict()` gives the same as plain values.

### Evidence

```python
print(call.trace.ladder())  # 0.021  <--  180 Ringing · INVITE  UDP 10.0.0.1:5060
call.trace.save("call.txt")  # the ladder, then every message in full
call.trace.save("call.pcapng")  # for Wireshark
call.trace.save("all.pcapng", rtp=call.rtp)  # with the audio (capture_rtp=True)
```

Both files leave out passwords and keys: Digest responses, Basic and Bearer credentials, passwords in URIs, SRTP keys and the ICE password. Numbers, names, addresses and message bodies stay, so review a file before you share it. `save(path, redact_secrets=False)` keeps everything. `redact(text)` cleans one message.

The capture is rebuilt from PJSIP's log, not taken from the wire, and says so in its header: times are those of the log, every message is written as one UDP packet even when it went over TCP or TLS, and a message above 4000 bytes is cut short. Use `tcpdump` when you need proof of what was on the network.

With `Settings(capture_rtp=True)`, or `await phone.configure(capture_rtp=True)` for the next calls, `call.rtp` lists the RTP and RTCP packets as `RtpPacket`: `at`, `direction` (`TX`, `RX`), `kind` (`RTP`, `RTCP`), `source`, `target` (`host:port`) and `data`, the packet from its RTP header on. They are copied as they pass PJSIP's media transport, so:

- With SRTP they are already decrypted, and `trace.save(rtp=...)` writes the audio of the call in the clear. Wireshark still names them SRTP, because the SDP says so.
- A digit sent as `rfc4733` or `inband` is in them. `redact_secrets` cleans the SIP messages only.
- What `tx_drop_pct` drops is listed as sent, and what `rx_drop_pct` drops is not listed.
- They stay in memory with the call, a few megabytes a minute. To write them somewhere else as they come, take them from `Call.Rtp`.

The trace can grow for a moment after the call has ended. PJSIP ends a call you hang up at once and exchanges the last messages afterwards: a `hangup()` that comes before the `100 Trying` returns its report first, and the `CANCEL`, its `200`, the `487` and the `ACK` reach `call.trace` some milliseconds later. Wait a moment (`await asyncio.sleep(0.2)`) before you save the trace of a call you have just hung up.

### Stream details

`report.raw` holds the rest. `dtmf_received` lists each digit with `method` and `duration_ms` (`None` when the end of an RFC 4733 digit was lost), and `dtmf_sent` lists the ones that went out the same way. `remote_offerer`, `connect_duration_ms` and `total_duration_ms` come from PJSUA. Each entry of `streams` has, besides the counters of `stats`:

| Fields | What |
|---|---|
| `ssrc`, `peer_ssrc`, `peer_cname` | Our RTP SSRC, the far end's as seen in its RTP, its RTCP CNAME (after its first RTCP report) |
| `tx_pt`, `rx_pt`, `tx_dtmf_pt`, `rx_dtmf_pt` | Negotiated payload types; `-1` without telephone-event |
| `direction`, `ptime_ms`, `vad`, `plc`, `cng` | SDP direction and codec settings |
| `remote_rtp`, `remote_rtcp`, `source_rtp`, `source_rtcp`, `local_rtp` | Addresses from the SDP, those packets really come from, and ours |
| `rx`, `tx` | Packets, loss, duplicates, reordering, jitter, `loss_period_ms` (min/mean/max/last) |
| `rx_ipdv_ms`, `rx_raw_jitter_ms`, `rtt_ms` | Delay variation between packets, unsmoothed jitter, RTCP round trip |
| `jitter_buffer` | Delay (`min`/`avg`/`max`/`dev_delay_ms`), prefetch, burst, and frames `lost`, `discarded`, `empty` |
| `xr`, `peer_xr` | With `rtcp_xr`: the RTCP-XR VoIP metrics we measured and sent, and those the far end reported about our audio (`loss_pct`, `discard_pct`, burst and gap density, `rtt_ms`, `end_system_delay_ms`, jitter buffer, and R factor and MOS when the sender fills them). `None` before the first report, which PJSIP sends 10 to 25 s into the call |

Test audio, as 16-bit mono PCM at 8 kHz. `noise()` is as loud as speech but has no pitch, so the AMD and `listen()` take it for someone talking:

```python
from simple_phone.media import noise, save_wav, silence, tone

pcm = tone(1000, 0.5) + silence(0.2) + noise(2)
await call.send("wav", save_wav("test.wav", pcm))
```

With speech engines:

```python
from simple_phone.media import PiperTTS, WhisperSTT

phone = AsyncPhone(..., tts=PiperTTS("en_US-lessac-medium"), stt=WhisperSTT("base"))
await call.say("Press 1 for billing.", interrupt=True)  # stops when the far end talks
text = await call.listen(timeout=10)  # the next sentence heard
```

Any object with `async transcribe(pcm, rate)` works as STT, and any object with `synthesize(text)` that yields `AudioFrame`s works as TTS.

## Capabilities and errors

```python
found = await phone.capabilities()
found.tls, found.srtp, found.video  # what this build of PJSIP has
found.transports  # ("udp", "tcp", "tls")
found.codecs  # ("PCMU/8000/1", "PCMA/8000/1", ...), in priority order
found.max_calls, found.max_accounts  # limits of one process
found.version, found.pjsip_version, found.platform
```

Ask before you offer a choice: the published wheels have no video, the codecs differ by platform, and a build of your own may have no TLS.

Every error of the library is a `PhoneError`. Catch the subclass, or compare `error.kind`, a stable name; do not parse the message. `error.native` is the PJSIP error behind it (`status`, `title`, `reason`), or `None`.

| Class | `kind` | When |
|---|---|---|
| `TransportError` | `transport` | Transport unsupported in this build, or not the one the address asks for; TLS handshake and certificate, name resolution, STUN/TURN/ICE |
| `PortInUse` (a `TransportError`) | `port` | The SIP port is taken |
| `CapacityError` | `capacity` | Too many calls, accounts or media ports for the process |
| `PoolTimeout` (also a `WaitTimeout`) | `capacity` | No free slot of `Limits.max_calls` in time |
| `MediaError` | `media` | Codec, WAV file, conference bridge, stream |
| `DeviceError` (a `MediaError`) | `device` | Sound card: no such device, cannot open |
| `RegistrationFailed` | `registration` | REGISTER refused; `code` and `reason`. Without a response the code is 503 and `reason` is PJSIP's cause, such as a refused TLS certificate |
| `AuthFailed` (a `RegistrationFailed`) | `auth` | REGISTER refused with 401, 403 or 407 |
| `CallFailed` | `call` | The call ended before what you waited for; `code` and `reason` |
| `CallEnded` | `ended` | An action on a call that is over |
| `WaitTimeout` (also a `TimeoutError`) | `timeout` | A wait ran out |
| `PhoneError` | `error` | Anything else; read `native` |

Wrong settings raise `ValueError` before anything starts.

### Cancelling

Cancelling the task that waits (`task.cancel()`, `asyncio.timeout()`, Ctrl+C) is safe at any point. It stops the wait, not PJSIP: what was already sent to it still runs, and what it started is undone.

| Cancelled inside | What is left |
|---|---|
| `phone.dial()`, `phone.call()` | No call: the one being dialled is hung up and its slot of `Limits` is free. If `dial()` had returned, the call is yours to hang up |
| `call.answer()` | The call, answered or still ringing: read `call.state` |
| `call.play()`, `phone.play()`, `playing()` | The sound stops and its player is freed |
| `call.recording()`, `phone.recording()` | The file is complete, with what was recorded so far |
| `call.hangup()` | The call still ends; only the wait for its report stops |
| `call.audio()`, `call.events()`, `phone.events()` | The stream is closed |
| `phone.account()` | No account: it is closed again, with its SIP port |

## PJSUA2 directly

```python
from simple_phone import pjsua2 as pj
```

This build allows 128 calls and 64 accounts per process; PJSIP's defaults are 4 and 8. Two rules apply to any Python code on PJSUA2:

- Keep `info = call.getInfo()` in a variable before iterating `info.media`. Otherwise the items point to freed memory.
- No `Call`, `Account` or `Buddy` may outlive `libDestroy()`.
