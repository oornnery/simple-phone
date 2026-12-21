# 0001: From a test phone to a SIP and media communication SDK

- Status: accepted
- Date: 2026-12-19

## Context

simple-phone (0.1.24) started as a SIP test phone: a command and a Python API over PJSUA2 (PJSIP 2.17) compiled into the wheel. The planned consumers are now a desktop softphone (Ardor), SIP Studio, a Voice AI SDK and telephony test tools. That changes what the library must guarantee: a public API that is enough on its own (no private attributes), structured errors, capabilities that can be queried, and a defined lifecycle.

This RFC records an audit of the real state and proposes a prioritized roadmap. No code was changed to write it.

### How the audit was done

- I read the code in `src/simple_phone/` (about 5,500 lines without the binding), the tests, the docs, the build scripts and the workflows.
- "Tested" below means an automated test exists. The tests in `test_api.py`, `test_media.py` and `native_checks.py` make real calls on 127.0.0.1 between local accounts (**simulated**). Those in `test_asterisk.py` run against Asterisk in Docker (**lab PBX**) and only when `ASTERISK_HOST` is set; CI does not run them.
- Nothing here was validated against a production PBX.
- The consumers (Vebrz Phone and the others) are not on this machine, so I did not check their code.

### State by area

Legend: **Exists** (implemented and tested), **Partial** (implemented, with a gap), **Missing**.

#### 1. Architecture and API

| Item | State | Note |
|---|---|---|
| Async API (`AsyncPhone`, `Call`) | Exists | Only partly typed: many methods have no return annotation |
| Sync API (`Phone`) | Partial | Wraps the async one generically; operations stopped by cancelling the task (`play(loop=True)`) block forever |
| Native thread | Exists | Only the engine thread calls PJSUA2; the API goes through `phone._run` and `call._do` |
| Typed events | Exists | 30 dataclasses in `events.py`; they are not `frozen` |
| Event ordering | Exists | One queue from the engine to the loop (`call_soon_threadsafe`) |
| Call identity | Exists | `ref` (internal), `call_id` (SIP) and `account_id` on every event |
| Consumers reaching private attributes | Partial | Vebrz Phone read `_hub.early` and `_endpoint.lib`; the causes were fixed in 0.1.23 and 0.1.24, but nothing guarantees there are no other cases |
| Account lifecycle | Missing | An account cannot be closed without closing the whole phone |
| Cancellation and shutdown | Partial | `close()` hangs up, unregisters and stops PJSIP; what happens when a task is cancelled inside `dial`, `answer` or `hangup` is neither documented nor tested |
| Immutable snapshots | Partial | `Report`, `Stats` and `Amd` are mutable dataclasses with a `raw: dict` |

#### 2. Accounts, transports and codecs

| Item | State | Note |
|---|---|---|
| Several accounts | Exists | 64 per process; tested with 64 accounts and 80 call legs (simulated) |
| A SIP port per account | Exists | Since 0.1.22; `local_port` per account, the next free one by default |
| DID routing | Exists | By the port the INVITE reached; tested only in simulation |
| UDP, TCP | Exists | One transport type per process (`transport` is global) |
| TLS | Missing from the wheels | `transport="tls"` exists, but CI builds with `PJSIP_TLS=0` on every platform. The skill says "no TLS on Windows"; the README and `docs/api.md` do not warn |
| Transport per account (UDP on one, TLS on another) | Missing | Needs `transport` out of the global settings |
| Codecs per call | Missing | `codec` is global and sets priorities once, when the phone opens |
| Build capabilities | Partial | `phone.codecs()` and `phone.devices()` exist; the PJSIP version and TLS are only in `_native/_build.py` (private) |
| Advertised Via, Contact and SDP | Partial | `public_address`, `contact_rewrite`, `via_rewrite` and `sdp_nat_rewrite` exist; no test checks the addresses behind a real NAT |

#### 3. Call control

| Feature | State | Test |
|---|---|---|
| Register and unregister | Exists | Simulated and Asterisk |
| Incoming and outgoing calls, answer, reject | Exists | Simulated and Asterisk |
| Cancel before the answer | Partial | It is `hangup()`; no dedicated CANCEL test |
| Mute and hold | Exists | Simulated (`hold`/`unhold`, RFC 3264 and 2543) |
| Attended transfer | Exists | Simulated |
| Blind transfer | Partial | `transfer()` exists; no dedicated test |
| Conference | Exists | Simulated, two calls |
| DTMF (RFC 4733, INFO, inband) | Exists | Simulated and Asterisk |
| Early media (183) | Exists | Simulated |
| PRACK | Partial | `Settings.prack`; no test |
| Session timers | Exists | Simulated |
| SIP MESSAGE (inside and outside a call) | Exists | Simulated |
| Presence and BLF | Exists | Simulated and Asterisk; a buddy follows one or the other |
| MWI | Exists | Asterisk |
| AMD | Exists | Simulated, with and without transcription |
| Extra headers | Exists | On the INVITE and on REGISTER |
| Dial rules | Missing | Only the normalization `1002` → `sip:1002@domain` |
| Real-time text (RFC 4103) | Exists | Simulated |

#### 4. Audio and media

| Item | State | Note |
|---|---|---|
| Device selection | Exists | `capture_device`, `playback_device`, `phone.devices()` |
| Gain and levels per call | Exists | `gain()`, `mute()`, `levels()` |
| WAV to the other side | Exists | `send("wav")`, `play()` |
| Local ringtone | Exists | `phone.play()`, since 0.1.23 |
| Sources: microphone, silence, echo, file | Exists | |
| Recording the remote audio | Exists | `record()` records only what arrives |
| Two-way recording, or separate channels | Missing | |
| Audio for AI | Exists | `call.audio()` (received PCM), `call.stream()` (sent PCM), `say()`, `listen()` |
| Echo cancellation | Partial | `ec_tail` (PJSIP's own); not measured |
| VAD | Exists | `Settings.vad` (PJSIP's silence suppression) |
| Noise reduction | Missing | PJSIP has none; it would need an external library |
| Compressed recording | Missing | WAV only |
| Device swap or loss during a call | Missing | Not investigated |
| Video | Missing | The build uses `--disable-video` |

#### 5. Quality and diagnosis

| Item | State | Note |
|---|---|---|
| Codec, packets, loss, jitter, RTT | Exists | `Stats` per call and `call.stats()` every second |
| PDD | Partial | `first_early_state_seconds` is in `report.raw`, with no field of its own |
| Estimated MOS | Exists | `mos_estimated`; `None` without samples |
| RTCP-XR | Exists | `xr` and `peer_xr`; R factor and MOS come as `None` (PJSIP does not compute them) |
| Duration and final code | Exists | `Report.connected_seconds`, `code`, `reason` |
| End reason (who hung up, Q.850) | Missing | |
| Ladder and full SIP messages | Exists | `call.trace`, `trace.flow()` |
| Source of each metric | Missing | Nothing says "measured here" or "reported by the other side", apart from the `xr`/`peer_xr` pair |
| JSON report | Partial | The CLI exports it (`--json`); the API gives `report.raw` |
| Sanitized evidence and PCAP | Missing | |

#### 6. Network and reconfiguration

| Item | State | Note |
|---|---|---|
| STUN, ICE, TURN | Partial | Configurable; no test |
| NAT and keepalive | Exists | Configurable; `nat_type()` |
| SRTP | Partial | `srtp` is configurable (libsrtp ships in PJSIP); no test |
| TLS | Missing from the wheels | See section 2 |
| RTP port range | Partial | 100 fixed ports per account: about 50 calls per account |
| Jitter buffer, QoS | Exists | Global |
| IP change | Exists | `phone.ip_changed()`, tested in simulation |
| Automatic reconnection | Partial | `register_retry`; an interface change is not detected |
| Classifying what changes during a call | Missing | `configure()` takes media and devices "from the next call on"; 26 fields are global and apply only when the phone opens; no table says so |

#### 7. Capabilities and errors

| Item | State | Note |
|---|---|---|
| Capabilities API | Missing | Loose pieces: `codecs()`, `devices()`, the constants `MAX_CALLS` and `MAX_ACCOUNTS` in `core.config` |
| Structured errors | Missing | `PhoneError(str(exc))`: the native cause becomes text. Only `RegistrationFailed`, `CallFailed`, `WaitTimeout` and `PoolTimeout` have fields |
| Telling categories apart | Missing | A port in use, a device, a transport and a capacity limit all arrive as the same `PhoneError`; validation arrives as `ValueError` |

#### 8. Earlier open items

| Item | State on 2026-12-19 |
|---|---|
| Validate DID and ladder on Windows with a lab PBX | Open. Needs a real call |
| Initial INVITE in the ladder | Fixed in 0.1.24 with a simulated test. Not confirmed on a real call |
| Remove the `_hub.early` access from Vebrz Phone | Not checked: the repository is not on this machine |
| Replace `winsound` with `phone.play()` | Not checked, for the same reason |
| SIP ports in the Windows firewall | Open. The docs warn; nobody checked |
| `AudioMediaPlayer` teardown | Fixed in PJSIP 2.18 (pjsip/pjproject#5045); the workaround (`detachPlayerEof`) is gone |
| Minimal reproduction for a PJSIP issue | Open. Only a Python stress script exists, outside the repository |
| Null ALSA in pre-push | **Cause found.** The tests' null configuration does not define `ctl.hw`; on a machine with a sound card PJSIP opens `hw:0` and fails. Adding `ctl.hw { @args [ CARD ] @args.CARD { type string } type hw card $CARD }` makes `simple-phone devices` work here. Still to apply in `tests/test_cli.py` |
| macOS wheels | In progress: PR 1 (`dev` → `main`), arm64, waiting for its first CI |

#### 9. Distribution

| Item | State | Note |
|---|---|---|
| Linux x86_64 and Windows x64 | Exists | Python 3.11 to 3.15; build, test and publishing are automatic on a tag |
| macOS | In progress | PR 1 |
| Install in a clean environment | Partial | cibuildwheel tests the wheel in a fresh environment; nothing tests `pip install` from PyPI |
| Docs per platform | Partial | TLS and opus differ by platform, and no single table says so |
| Licenses and third-party notices | Missing | Only `LICENSE` (GPL-2.0-or-later). PJSIP bundles libsrtp, Speex, GSM, iLBC, G.722.1, libresample and WebRTC AEC, and the local Linux build links opus (I did not check whether the published wheel includes it: CI does not install opus in the container); the wheel has no third-party notices file |
| SWIG bindings | Exists | Generated; our additions are in `packaging/pjsua2_extra.i` |

#### 10. Tests and documentation

| Item | State | Note |
|---|---|---|
| Unit and local integration | Exists | 95 tests; real calls on 127.0.0.1 |
| Lab PBX | Partial | 7 tests with Asterisk, outside CI |
| SIPp | Missing | |
| Concurrency and capacity | Partial | 64 accounts and 80 legs; the 60-call stress with WAV and AMD is manual |
| Cancellation and shutdown | Missing | |
| Examples | Exists | 12, one of them synchronous; none with a GUI |
| Skill for agents | Exists | Up to date as of 0.1.23 |
| CLI with human and JSON output | Exists | |

## Proposal

Evolve in small phases, each one releasable. Working code is not rewritten: every item below adds what is missing or makes public what is private today.

### Phase 0: close what is open (days)

| Item | Acceptance criterion |
|---|---|
| Null ALSA in the tests | `bash scripts/check.sh` passes on this machine with no failures; pre-push passes without `--no-verify` |
| macOS arm64 wheels | PR 1 green on the three systems; README, docs and skill mention macOS |
| TLS docs | README, `docs/api.md` and `docs/cli.md` say the wheels have no TLS |
| Real validation | One incoming call on Windows with a lab PBX: the right account rings and the INVITE is the first line of the ladder (needs the user) |

### Phase 1: the SDK contract (the base for the consumers)

| Item | Acceptance criterion |
|---|---|
| `phone.capabilities()` | Returns the PJSIP version, codecs, transports, TLS, SRTP, video, account and call limits and the platform; documented; one test per platform compares it with the build |
| Structured errors | Subclasses of `PhoneError` with a stable `code` and `native` (PJSIP status and text): registration, authentication, transport, port, capacity, media, device. `PhoneError` stays the base, so an existing `except PhoneError` keeps working |
| Close one account | `await other.close()` unregisters and removes only that account and its transport; calls on other accounts go on; tested with a live call on another account |
| Defined cancellation | Documented and tested: cancelling the task inside `dial`, `call`, `answer`, `play` and `hangup` leaves no call and no native resource behind |
| Sync `Phone` with a stop | A way to stop `play(loop=True)` without a thread of the user's own; tested in `SyncPhoneTest` |
| Typing | Every public method has a return annotation; `ty` reports no errors |
| Settings table | `docs/api.md` classifies each `Settings` field: changes during a call, applies to the next call, needs the phone reopened |
| Third-party notices | A file with the licenses of the bundled components, shipped in the wheels and checked by `check_package.py` |

### Phase 2: media and diagnosis

| Item | Acceptance criterion |
|---|---|
| Two-way recording | `record(path, mix="both")` and separate channels (stereo: received and sent); the default still records only what arrives |
| Full report | `Report` gains PDD, who ended the call and why, each metric marked as local or from the other side, and `None` when there are no samples; `report.to_json()` |
| Evidence | Export the ladder and the SIP messages with passwords and credentials removed |
| Reconstructed PCAP | Signalling exported as PCAP, marked as rebuilt from the log (not captured on the wire) |
| Devices during a call | Swapping a device and losing one during a call: defined behaviour, an event and a test |

### Phase 3: transport, codecs and network

| Item | Acceptance criterion |
|---|---|
| TLS in the wheels | Linux and macOS with OpenSSL bundled; Windows assessed separately; a test call over TLS |
| Transport per account | UDP, TCP and TLS accounts on one phone; tested with two accounts of different types |
| Codecs per call | Codec order per account and per call; a test checks the offered SDP |
| RTP range per account | Configurable size; more than 50 calls on one account |
| SRTP, ICE, TURN, PRACK, blind transfer, CANCEL | One test each, simulated or on Asterisk |
| Reconfiguration | Change one account without dropping the calls of the others, where PJSIP allows; the rest documented as "needs the phone reopened" |

### Phase 4: tests and consumers

| Item | Acceptance criterion |
|---|---|
| Asterisk in CI | The 7 tests run in a GitHub Actions job |
| SIPp scenarios | Cases Asterisk does not cover: out-of-order responses, retransmission, a DID in To |
| Stress test in the repository | The 60-call test with WAV and AMD becomes a versioned script, outside the fast suite |
| Player bug reproduction | A minimal program in C++ or raw Python over PJSUA2, and the issue opened on PJSIP |
| Examples | One GUI example and one voice-agent example, using only the public API |

### Later

Video, noise reduction, compressed recording and dial rules. No consumer asks for them today; they stay out until one does.

### Renaming

Checked on 2026-12-19 on PyPI and GitHub's repository search. No trademark search was done (INPI, USPTO, EUIPO).

| Name | PyPI | GitHub (repositories with the name) | Note |
|---|---|---|---|
| Sinal | Free | 1,949 | Close to "Signal", the brand of a messaging app: risk of confusion in the same field |
| Linha | Free | 5,002 | A very common word: hard to search; close to "LINE", another messaging app |
| Fonema | Taken (1.0.8, 2023) | 95 | A library of Portuguese phonemes |
| Fonia | Taken (0.2.2, active) | 70 | A speech-to-text CLI |
| Pulso | Taken (0.1.2, 2025) | 3,575 | |
| Sonus | Taken (0.6.5, 2024) | 956 | A known speech recognition project (640 stars) |
| Vocalis | Taken (0.1.0, 2026) | 539 | AI voice dictation |

**Decision (2026-12-19): none of these names was accepted.** The project keeps the name simple-phone until a new candidate is proposed and approved.

What any rename touches: the distribution name on PyPI, the Python package and imports (`simple_phone`), the command (`simple-phone`), the wheel names, PyPI trusted publishing (tied to the project name), the repository and badge URLs, the docs and examples, the skill (`npx skills add oornnery/simple-phone`) and every consumer.

Proposed transition, once a name is chosen:

1. Publish the new name with the same code.
2. Keep `simple-phone` on PyPI as a thin package that depends on the new one and re-exports `simple_phone`, with a deprecation warning, for at least two minor versions.
3. Keep the `simple-phone` command as an alias of the new one for the same period.
4. Rename the repository on GitHub (it redirects the old address) and update the skill.

## Alternatives

- **Rewrite the core before growing.** Rejected: the core works, has tests with real calls, and the gaps are on the surface (errors, capabilities, account lifecycle).
- **A new package for the SDK, with simple-phone underneath.** Rejected: it would duplicate the public API, and the consumers would still need features from the core.
- **Expose raw PJSUA2 to the consumers.** Rejected as the main path: native objects outside the engine thread crash the process. It stays available as an escape hatch.
- **Rename now.** Postponed: no candidate was accepted, and renaming in the middle of Phase 1 would double the consumers' work.

## Consequences

- Consumers depend only on the public API; reaching into `_hub` and `_endpoint` is no longer needed.
- Structured errors and capabilities enlarge the public surface, which then has to stay compatible across versions.
- TLS in the wheels makes them bigger and brings OpenSSL into the package, with the security updates that demands.
- Asterisk and SIPp in CI make CI slower.
- The library stays without a GUI, call-history storage or an automation editor: those belong to the consumers.
- To watch: the limit of one phone per process (PJSIP is a singleton) remains, and nothing in this RFC removes it.
