# Changelog

## 0.1.38

- `inband` and `rfc4733` digits sent close together in one call all arrive: they wait for each other. The RTP events went out in place of the audio, so the tones that met them were lost, while `call.dtmf_sent` listed them. Digits that waited and are then refused come as `AsyncPhone.Warning`, since `dtmf()` has already returned.

## 0.1.37

- Calls, messages, subscriptions, MWI and PUBLISH go to the `server`, `port` and `transport` of the account, as the REGISTER did. Without a `proxy`, they went to port 5060 of the `domain` over UDP, also from a TLS account. A dialed URI with another host or port still goes straight there, and so does a subscription to one, also when it ends and starts again.
- `Call.Redirected.target` has the port of the URI. It came without it.
- `Settings.publish` sends the offline presence again, with its note and activity, after each REGISTER that opens a new publication. Only the online one was sent.
- `AsyncPhone.PublishFailed` comes from the right account when two of them have the same user and domain, and when an account closes while the server does not answer. Closing an account waits up to 1 s for the answer to its last PUBLISH.

## 0.1.36

- Android wheels (`arm64_v8a` and `x86_64`, Python 3.13 to 3.15), as artifacts of the `android` workflow and not on PyPI yet: calls with the app open, sound through OpenSL ES.
- **Breaking:** `Call.DtmfSent` comes once per digit, when the digit starts to go out, with `digit`, `method` and `duration_ms`. It came once per `dtmf()`, with all of them in `digits`. `call.dtmf_sent` has the digits that went out, so it fills up as they do.
- `Call.DtmfEnded` tells when a received digit ends and its `duration_ms`; `Call.Dtmf` still comes when it starts. `report.raw["dtmf_sent"]` lists the digits sent, as `dtmf_received` does for the others.
- `Settings.capture_rtp` keeps the RTP and RTCP packets of a call, with time, direction and both addresses: `call.rtp`, and `Call.Rtp` as they come. `call.trace.save("call.pcapng", rtp=call.rtp)` puts them in the same capture as the SIP. Off by default.
- `phone.dial()`, `call()` and `dial_all()` take `codec=`, for that call only, in place of `Settings.codec`.
- `await call.round_trip()` measures how long the audio takes to go and come back from a far end that echoes it, in milliseconds, jitter buffers included.
- `async with phone.recording("mic.wav") as microphone` records the microphone without a call, and `await microphone.level()` feeds a meter. A sound card that does not open raises `DeviceError`.
- `phone.account(..., limits=Limits(...))` gives an account slots and pacing of its own, inside the phone's. Its queue takes no slot from the other accounts.
- `AsyncPhone()` without `server` and `user` opens PJSIP alone, with the settings every account shares. All its accounts come from `phone.account()`, so any of them closes and opens again while the calls of the others go on. Before, the first account could only close with the phone.
- `Settings.publish` sends the presence of `set_presence()` to the server with PUBLISH (RFC 3903), for the servers that keep it themselves. `AsyncPhone.PublishFailed` says when the server refuses it. Off by default.
- `set_presence(online, note, activity=None)` takes `"away"` or `"busy"`, sent as RPID (RFC 4480), and `AsyncPhone.Presence.activity` carries what the other side sent.
- Fixed: an account closed and opened again at once failed with `PortInUse` for about 5 s when it had registered. It takes the next SIP port.
- Fixed: on Python 3.11, dials started together could all pass `Limits.max_calls`.
- Fixed: `hold()` or `unhold()` during another re-INVITE, such as the one ICE sends right after the answer, failed with `PJ_EINVALIDOP`. It now waits for that one to finish. When both ends hold at once and both are refused (491), it tries again.
- Fixed: when both ends held and resumed a call, the audio of an end often did not come back. PJSIP gave the new audio port the number of the old one, and the library took it for the same port.
- Fixed: a sound of `call.playing()` or `call.play()` went silent for good after a hold. It now waits during the hold and goes on from the same place, and `position()` stands still meanwhile.

## 0.1.35

- A transfer gives a `Call` to each call it starts: `AsyncPhone.Transferred` carries the new `call` and the `origin` it came from, on the phone that got the REFER (an outgoing call) and on the target (an incoming call that replaces the one it had). Those calls had no `Call`, so an application could not see them or hang them up.

## 0.1.34

- The warning of a close that takes more than 15 s now ends with PJSIP's last log lines, which say at what step it is.
- Documented: the trace of a call you hang up can get its last messages (a `CANCEL`, its `487` and `ACK`) a moment after the call has ended.
- `phone.playing()` and `call.playing()` take `start=`, the seconds into the file where the sound begins, and the sound has `sound.position()`, the seconds it is at, counted by its own clock (right to about a tenth of a second). To go back a little after an interruption, read the position and open the sound again with `start=`.

## 0.1.33

- A REGISTER that got no response says why: `RegistrationFailed.reason` and `AsyncPhone.Registration.reason` carry PJSIP's cause, e.g. `SSL certificate verification error (PJSIP_TLS_ECERTVERIF)`, where they used to say only `Service Unavailable`. The code is still 503.

## 0.1.32

- `async with phone.playing(path, loop=False) as sound:` and `call.playing(...)` play a WAV while the block runs, with no task of your own, and stop it after the block, also on an error. `sound.pause()` and `sound.resume()` keep the place in the file and work from any thread; `await sound.wait()` waits for the end. `play()` is unchanged.
- `async with call.recording(path, mix=...)` records for the block: the file is complete after it.
- `async with await phone.account(...) as account:` closes the account after the block.
- Fixed: `phone.registered` stayed `True` after the phone that opened PJSIP was closed, although it had unregistered.

## 0.1.31

- `simple-phone[stt,tts]` installs on Python 3.15 instead of failing: there the extras bring nothing, because onnxruntime has no wheel for it yet, and `WhisperSTT` and `PiperTTS` say so when used.

## 0.1.30

- PJSIP 2.18 (from 2.17). It fixes the use after free of a deleted `AudioMediaPlayer`'s EOF callback (pjsip/pjproject#5045), so simple-phone's own workaround, `detachPlayerEof`, is gone. 2.18 also fixes 49 security issues, makes the parallel conference bridge the default, and makes the number of PJSUA transports configurable: `config_site.h` sets it to 64, one per account, instead of patching PJSIP's header. Its DTLS-SRTP certificate uses an EC key; simple-phone does not use DTLS-SRTP.

## 0.1.29

- `THIRD_PARTY_NOTICES.md` no longer lists G.722.1: the codec was never in the wheels (PJSIP leaves it off, because Poly licenses it under its own agreement).
- Fixed: `phone.account()` with the id of an account whose `close()` had not finished raised "Duplicate account_id". It now waits for that close.

## 0.1.28

- 0.1.27 was tagged but not published: a test failed on the macOS runner. Its changes, below, ship in this version.
- Tests of lost, repeated and late SIP messages over UDP (`tests/test_signalling.py`), and `scripts/stress.py`: 60 calls at once with a WAV, AMD and a two-way recording, run by CI.
- `scripts/player_eof.cpp`: a minimal PJSUA2 program that shows the use after free of a deleted `AudioMediaPlayer`'s EOF callback, which simple-phone works around.
- The `stt` and `tts` extras need Python 3.14 or older: onnxruntime has no wheels for 3.15 yet.

## 0.1.27

- Two-way recording: `call.record(path, mix="both")` mixes the two sides and `mix="stereo"` keeps received audio on the left channel and sent on the right (16 kHz). `Settings.record_mix` and `--record-mix` do it from the start. The default still records only what arrives.
- `Report` says who ended the call and why (`ended_by`, `end_reason`, `end_cause`) and the post-dial delay (`pdd_seconds`). `report.stats.metrics` gives each measure its unit and source (measured here, or told by the far end) and `None` without a sample. `report.to_json()` and `to_dict()`.
- Evidence of a call: `call.trace.ladder()`, `text()` and `save(path)`, as text or as a `.pcapng` rebuilt from the log and marked so. Passwords and keys are removed. On the command line, `--save-trace FILE`.
- Sound devices during a call: `phone.configure(playback_device=...)` moves the calls in progress to the new device, for every account. When the card fails, the calls go on without it and `AsyncPhone.DeviceLost` says so. `devices()` sees what was plugged in since the phone opened, while no card is in use.
- TLS in the wheels of every platform: `transport="tls"`, with TLS 1.2 and 1.3 and the server's certificate checked. Linux and macOS carry OpenSSL 3.5, linked in; Windows uses its own TLS and certificate store. New settings `tls_cert_file` and `tls_key_file`. With TLS, `srtp="mandatory"` works. The Linux and macOS wheels, as a whole, are under GPL-3.0-or-later because of OpenSSL's license ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
- Each account has its own `transport`, `bind_address`, `public_address` and TLS settings: UDP, TCP and TLS on one phone. `phone.uri` ends in `;transport=tcp` or `tls` when it is not UDP.
- Each account has its own `codec` list, and `configure(codec=...)` changes it for the next call.
- `rtp_range`: how many RTP ports an account has (100 by default). Raise it for more than 50 calls on one account. A new account takes the ports above the ones already open.
- Closing a phone that takes more than 15 seconds gives a `RuntimeWarning` that says where PJSIP is, instead of nothing.
- Fixed: a call PJSIP refused at once (e.g. a TCP address dialled from a UDP account) raised `KeyError` instead of the `TransportError` behind it.
- Fixed: with `ice=True`, the INVITE we sent was missing from the call's SIP events and ladder. It leaves after the candidates are gathered, when the call was no longer marked as dialling.
- Fixed: a recording is complete when the call has ended. The file could still lack its header for an instant.
- Fixed: `call.request()` could return the response to an earlier request. PJSIP reuses the address of a finished transaction, and `request_id` was that address; it is now a number of its own.
- `listen()`, AMD and recording take the audio from PJSIP in one copy, instead of one Python integer per byte: 0.2 ms less of Python for each 20 ms of audio.

## 0.1.26

- `await phone.capabilities()`: what this install can do (PJSIP version, transports, TLS, SRTP, video, codecs, the limits of a process), so an application asks before it tries.
- Structured errors. `PhoneError` has a stable `kind` and `native` (the PJSIP status, title and reason). New subclasses: `TransportError`, `PortInUse`, `CapacityError`, `MediaError`, `DeviceError`, `AuthFailed` (a `RegistrationFailed` for 401, 403 and 407) and `CallEnded`. The old classes and messages are unchanged, so `except PhoneError` code keeps working.
- `await account.close()` on a phone from `phone.account()` removes that account alone: its calls end, it unregisters and its SIP port is free again. It used to do nothing until the first phone closed.
- An action on a finished call raises `CallEnded` (a `PhoneError`) instead of a bare `PhoneError`.
- Cancelling is defined and tested: cancelling the task inside `dial`, `call`, `answer`, `play`, `hangup` or `account` leaves no call, player, slot or account behind. A cancelled `dial()` used to leave its call ringing, and a cancelled `hangup()` could leave the call up. What was already sent to PJSIP now always runs, and what it started is undone.
- The synchronous `Phone.play(path, loop=True)` returns at once with a future; `cancel()` on it stops the sound. It used to block for ever.
- `phone.configure()` also takes `wav_loop`, `text`, `follow_redirects`, `accept_transfers` and the `amd_*` limits, and `phone.settings` follows what it changed. `docs/api.md` says when each setting takes effect: during a call, from the next call, when the account opens or when the phone opens.
- `phone.account()` that fails to register (or is cancelled) leaves no account behind, so the same `account_id` can be tried again.
- Every public method has a return annotation. `call.wait_for(Call.Dtmf)` is typed as returning a `Call.Dtmf`, and `call.events(Call.Sip)` as yielding `Call.Sip`.
- The wheels ship `THIRD_PARTY_NOTICES.md` with the licenses of the code compiled into them (PJSIP, Speex, GSM, iLBC, G.722.1, libresample, libSRTP, WebRTC).
- `simple-phone devices` and `simple-phone doctor` without a server use any free SIP port: they failed when another phone held 5070.
- Fixed: an error kept by the program (an `except` that stores it, the results of `dial_all()`) also kept the native call alive. Destroyed after the phone closed, it crashed the process on Windows; destroyed earlier, it could cut the events of the next call.

## 0.1.25

- macOS wheels for Apple Silicon (arm64, macOS 11 or later), built with CoreAudio on `macos-15` and tested in CI. No opus and no TLS, as on Windows. The microphone and speaker have not been tried on a real Mac yet.
- Docs: the published wheels are built without TLS; `transport="tls"` raises `PhoneError` ("Unsupported transport") unless PJSIP is built with `PJSIP_TLS=1`. The README, `docs/api.md`, `docs/cli.md` and the skill now say so.
- Tests: the null ALSA configuration defines `ctl.hw`, so the sound-card tests also pass on a machine that has a sound card.

## 0.1.24

- Fixed: an incoming INVITE whose To named no account (a DID the PBX put there) was missing from its call's SIP events and ladder. It is logged before PJSIP creates the call and was held for "no account", while the call looked only under its own account. The call now also takes what was held with no account for its Call-ID, with `account_id` set to the call's account.

## 0.1.23

- `phone.play(path, loop=False)` plays a WAV on this phone's speaker, the same `playback_device` the calls use (a ringtone, key tones), with no call. It returns once played; cancel its task to stop it, and a loop plays until then. Without a call using the microphone, the sound card opens in speaker-only mode, so playing does not turn the microphone on.

## 0.1.22

- Each account has its own SIP port: `phone.account()` takes the next free one (5071 after 5070). An incoming request whose To or Request-URI user matches no account, such as a DID a PBX puts there, now goes to the account that owns the port it reached. Before, every account shared one port and PJSUA gave such calls to the first account. `routeIncomingByTransport` in `packaging/pjsua2_extra.i`; the build raises PJSUA's 8-transport table to `PJSUA_MAX_ACC`. Open firewalls for every account's port.

## 0.1.21

- Higher native limits: 128 calls (was 64), 64 accounts (was 8), 128 players and recorders, 1024 buddies (BLF and presence) and 1024 sockets. `Settings.max_calls` and `Limits.max_calls` go up to 128.
- The conference bridge is sized from `max_calls` (8 slots a call): a phone with many calls that send a WAV, record and run AMD no longer runs out of its 254 default slots.
- A 65th account fails with "At most 64 accounts per process" instead of a PJSIP error.
- Fixed a crash (segmentation fault) when calls that send a WAV hang up: PJSUA2's `AudioMediaPlayer` leaves its end-of-file callback on the WAV port, which the bridge destroys later, so a loop reaching its end just then called a deleted player. Players now unhook it before they go (`detachPlayerEof` in `packaging/pjsua2_extra.i`). Seen with 60 calls looping a WAV and running AMD, hung up together.

## 0.1.20

The 0.1.19 changes, which were tagged but never published: a test waited a fixed 20 s for RTCP-XR, which PJSIP may send later. It now waits for the reports.

## 0.1.19 (not published)

- More `Settings`, each passed to PJSUA2 as is; without them nothing changes on the wire:
  - `display_name`: `"Name" <sip:...>` in From and Contact.
  - `register_expires`, `register_retry`, `register_headers`: REGISTER's `Expires`, the wait before retrying a failed one, and headers on REGISTER only.
  - `keepalive`, `contact_rewrite`, `via_rewrite`, `sdp_nat_rewrite`: NAT handling, to see what a SBC does without PJSUA's rewrites.
  - `session_expires` (with `session_timer`), `hold_type` (`rfc2543` holds with `c=0.0.0.0`), `rtcp_mux`, `qos` (DSCP marks).
  - Process-wide media tuning: `ptime`, `vad`, `jb_init_ms`, `jb_max_ms`, and `rx_drop_pct`/`tx_drop_pct` to simulate packet loss without `netem`.
  - SIP timers `sip_t1_ms`, `sip_t2_ms`, `sip_t4_ms` and `sip_timeout_ms`: a dead target fails with 408 as soon as you want.
- `rtcp_xr`: RTCP-XR VoIP metrics (RFC 3611). The native build now includes XR, and each stream reports `xr` (what we measured) and `peer_xr` (what the far end reported).
- `Settings.user_agent` (`--user-agent`): the `User-Agent` header on every request, REGISTER and INVITE included. Without it there is none: PJSUA2, unlike PJSUA, sends no `User-Agent` by default. It is shared by all accounts of the process, like `compact_headers`.

## 0.1.18

- Profiles can be TOML (`.toml`), which takes comments; `examples/accounts/pbx-full.toml` is `pbx-full.json` in TOML. JSON still works.
- The command's RTP table no longer cuts values: one small table per stream, with the stream, codec and remote address in its title (and where RTP really comes from, when that differs), so the rows fit 80 columns.
- Fixed: `call` and `answer` hung up right after the answer when `--dtmf-delay` or `--media-delay` was not before `--duration` (the DTMF default delay is 2 s, so `--duration 2 --dtmf 1` did it). The step is now skipped with a warning and the call lasts `--duration`.
- docs/cli.md: two accounts on this machine from two terminals, with their own ports.

## 0.1.17

- DTMF received carries its duration: `report.raw["dtmf_received"]` entries have `method` and `duration_ms` (from PJSUA's `onDtmfEvent`), and the command prints them. An RFC 4733 digit and a SIP INFO in flight together each get their own end.
- Stream details in `report.raw["streams"]`: SSRC (ours and the far end's, read from the RTP sessions), the peer's RTCP CNAME, payload types (audio and telephone-event), SDP direction, ptime/VAD/PLC/CNG, RTCP addresses (SDP and real source), the whole jitter buffer, IPDV, unsmoothed jitter and loss periods. The command's stream table adds PT and SSRC.
- Native: `PJMEDIA_RTCP_STAT_HAS_IPDV` and `PJMEDIA_RTCP_STAT_HAS_RAW_JITTER` are on, and the binding adds `streamSsrc()`.
- `call.levels()`: the audio level now, 0 to 100, from the far end (`rx`) and to it (`tx`).
- `Phone.Registration.expires`: the seconds the registrar granted. The report adds `remote_offerer`, `connect_duration_ms` and `total_duration_ms` from PJSUA.

## 0.1.16

- Fixed: `phone.request()` (and `options`, `message`) and `call.request()` paired a response with the oldest waiting request of the same method. Two requests in flight could swap answers, and a response that came after its request timed out answered the next one. Each response now carries `request_id` (`Phone.Response`, `Call.Transaction`) and goes to its own request; a late one is dropped.
- `release.yml` builds and tests the Linux and Windows wheels on every push to `main` and every pull request, not only on a tag; it still publishes only on a tag.

## 0.1.15

- Windows x64 wheels, Python 3.11 to 3.15. PJSIP is built with MSBuild (`scripts/build_pjsip.ps1`); audio through Windows' sound devices. Built-in codecs only (no opus), no TLS.
- Fixed: the presence note (`Phone.Presence.note`) could come out empty; it was read from a freed `BuddyInfo`.
- Fixed: on a Windows console or pipe in cp1252, the command crashed with `UnicodeEncodeError` on characters such as `→`; it now prints `?` in their place.
- `release.yml` can run by hand (`workflow_dispatch`) to build and test the wheels without publishing.
- Windows-only failures show up before a release: `check.sh` runs `ty` with `--python-platform win32` and the CLI tests in a cp1252 pipe, and `scripts/ci-windows.sh` builds the Windows wheel from WSL and runs its tests on Windows.

## 0.1.14

- AMD defaults fit longer greetings: `amd_greeting_ms` 2000 (was 1500) and `amd_max_words` 6 (was 3). Real calls where a person said "Alô, boa tarde, quem fala?" came out `machine`; with these values they are `human`, and IVRs and voicemail greetings are still `machine`. Asterisk's values: `amd_greeting_ms=1500`, `amd_max_words=3`.
- AMD: a beep counts as voicemail only when it sounds alone. A busy tone after the far end hung up (425 Hz, 250 ms on and off) was taken for a beep.

## 0.1.13

- `--amd-transcribe S` (with `--stt-model`, `--stt-language`) on `call` and `amd`: Whisper transcribes S seconds and the words correct the verdict (`voicemail`, `sit`, `ivr`). The summary shows the latest verdict.
- `simple-phone amd FILE.wav` replays a recording through the AMD, offline, and prints each decision with its reason; `--amd-*` options try other limits, `--answered-at` marks the answer.

## 0.1.12

- Python 3.11, 3.12 and 3.13 are supported, next to 3.14 and 3.15: wheels for cp311 to cp315 on Linux x86_64. The command's typo suggestions need 3.14 and the lazy imports 3.15; older versions run without them.
- Windows is not supported yet; AGENTS.md lists what a Windows wheel needs.

## 0.1.11

- AMD reads SIP with the audio: speech in early media (183) followed by a failure (4xx-6xx) without an answer is `sit`, a network announcement, with or without SIT tones. Ringback tones do not count as speech.
- Optional, because STT is costly: `call.amd(transcribe=8)` transcribes 8 s of the far end with the phone's STT and corrects the verdict by its words, in Portuguese and English: `voicemail` ("leave a message"), `sit` ("not in service"), and the new result `ivr` ("press 1"). A beep, SIT tones or an announcement still win. The transcript is in `amd.raw["transcript"]`.

## 0.1.10

- AMD: `silence` is provisional. An IVR that answers mute and speaks seconds later used to stay `silence`; now the voice pattern starts over from the first voice, with the same limits, and its result (`machine`, `human` or `unsure`) follows as a new decision. The reason says so (`greeting longer than 1500ms after 3.0 s of silence`), and the result has `leading_silence_ms`. `machine`, `human`, `unsure` and `sit` stay final.
- AMD limits are settings: `amd_initial_silence_ms`, `amd_greeting_ms`, `amd_after_greeting_silence_ms`, `amd_total_ms`, `amd_voice_rms`, `amd_max_words`, with Asterisk's defaults. `call.amd(...)` takes the same names for one call. The command has `--amd-initial-silence` and `--amd-greeting`.

## 0.1.9

- `--compact-headers` (`Settings.compact_headers`) sends SIP header names in compact form: `i:`, `f:`, `t:`, `v:`... PJSUA2 does not expose this, so the binding gets `setCompactForm()` from `packaging/pjsua2_extra.i`.
- Received messages read every compact header form. Only eight were mapped before: a NOTIFY with `o: dialog` was not seen as BLF.
- The command can send generated audio: `--media tone` (`--tone HZ`) and `--media noise`. `--loop` repeats `--wav`.
- `--media-delay` sends silence after the answer before the media starts; `--answer-delay` lets `answer` ring first. Media and DTMF run in the order of their delays.
- Example profiles for a PBX, a trunk, NAT and a test answerer, a Profiles section in `docs/cli.md`, and README recipes for the command.

## 0.1.8

- `call` and `answer` work without an account too: `simple-phone call 1002@192.0.2.10` dials the host directly, and `simple-phone answer` waits on this machine. With neither `--server` nor `--profile`, the `From` user is `simple-phone` and nothing registers.
- A typo names the typo: `--verion` is an unrecognized argument, and a misspelt command gets a suggestion. The help lists `options` and `message`.

## 0.1.7

- `simple-phone options pbx.example.com` works with the target alone, like curl. Without `--server` the target's host is the server, the `From` user is `simple-phone` and nothing registers. A bare host is sent to as `sip:host`.
- `options` and `message` exit with 0 on any response (a PBX answers 401 to requests without credentials) and 1 when none arrives.
- Fixed: the text of `message` went into `Settings.text` (real-time text), whose name it shared.

## 0.1.6

- A failure while PJSIP starts (port in use, unknown codec or audio device) prints `error: ...` instead of a traceback. In the API it is a `PhoneError`.
- `capture_device` and `playback_device` must be ids from `simple-phone devices`. An unknown id used to give a silent call.
- `unregister()` raises `WaitTimeout` on timeout, like the other waits.
- The tests run the audio-device paths (device list, mic, speaker) on ALSA null devices, so they run in CI without a sound card.

## 0.1.5

- Wheels for Python 3.15, next to 3.14. `uvx simple-phone` works without `--python`.
- `simple-phone options DEST` and `simple-phone message DEST TEXT` send one request and print the SIP response like an HTTP client: status line, headers and body.
- A target can be `user@host`, besides a number or a `sip:` URI.
- Fixed: `simple-phone devices` showed a SWIG pointer as the id, and Python warned about a leak per device. The id is now the position in the list.
- On Python 3.15, lazy imports (PEP 810) cut `simple-phone --version` from about 750 ms to 330 ms.

## 0.1.4

- `simple_phone.media` makes test audio: `tone(hz, seconds)`, `noise(seconds)` (as loud as speech, with no pitch), `silence(seconds)` and `save_wav(path, pcm)`.
- The examples and tests use them instead of their own copies.

## 0.1.3

- `phone.account(user="1002")` adds an account from keyword fields: it keeps this phone's settings except the ones passed, and takes RTP ports 200 above the last account. A `Settings` or a profile path still works.
- A `pathlib.Path` works as `wav` and `record` in `Settings` and `call.answer()`.
- The examples stand alone: no `local.py` helper and no `Settings`.

## 0.1.2

- `PiperTTS` and `WhisperSTT` default to English: the voice `en_US-lessac-medium` and `language="en"`. For Portuguese, pass `PiperTTS("pt_BR-faber-medium")` and `WhisperSTT("base", language="pt")`.
- The examples are in English, comments and output included.

## 0.1.1

- The most complex functions are split into smaller ones. complexipy passes its default limit of 15. Behavior is the same.
- `Settings` errors name the field and its allowed values or range, e.g. `port must be between 1 and 65535`.
- The README starts with install and usage. The release steps include `uv lock` and this changelog.

## 0.1.0

The API has one way to do each thing. Code written for 0.0.1 needs these changes:

- Settings go in as keyword arguments, and the password only as `password=`: `AsyncPhone(server=..., user=..., password=...)`. `DigestAuth` is gone.
- Media is named by a string: `call.send("echo")`, `call.send("wav", file, loop=True)`, `call.record(path)`, `call.speaker()`. The source and sink classes are gone.
- Handlers use `@phone.on(Type, **filters)` only. `on_*` methods in a subclass are no longer called.
- Removed events: `Registered`, `RegistrationFailed`, `AccountChanged`, `Info`, `AudioChanged`, `Recording`, `Insight`. Registration state arrives as `AsyncPhone.Registration`.
- `Call.evidence` and `Call.receive` are gone.

Added:

- `call.emit(event)` adds an event of your own to a call. `CallEvent` and `PhoneEvent` are exported for it.
- `Call.dtmf_sent`, next to `Call.dtmf_received`.

Command line:

- Options you leave out no longer override the profile.
- `--dtmf` and `--dtmf-delay` also work with `answer`.

## 0.0.1

First version: PJSIP 2.17 compiled into the wheel, `AsyncPhone` and `Phone` with typed events, the `simple-phone` command (`call`, `answer`, `doctor`, `devices`), tests against Asterisk in Docker, and CI that publishes to PyPI.
