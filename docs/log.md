# Log

## 2026-12-23

- Bug: the in-band digit of `test_gather_listen_and_inband_dtmf` was not heard, once, on macOS → the test sent the 0.1 s tone before the tap that listens was in place, and a pause of 0.15 s of the machine between the two loses all of it → start to listen before what must be heard; the order is now fixed, in the same test.
- Bug: `test_recording_both_sides` found a recording 2 s shorter than expected, once → the expected time included closing the file, which waits for the disk → measure up to the stop; a pause of 2 s in the close now passes.
- Bug: `inband` digits sent next to `rfc4733` ones, before or after, did not reach the far end, and `Call.DtmfSent` listed them → PJMEDIA sends the RTP events in place of the audio, and each method had its own queue → what shares the audio stream takes turns: one queue in `core/call.py`. `test_inband_and_rfc4733_digits_go_out_one_after_the_other`.
- Bug: calls and subscriptions left for port 5060 over UDP, whatever the `port` and `transport` of the account (reported by Sonare) → only the registrar URI had them, and the tests either dialed full URIs or set a `proxy` → the account has a route to its server, which PJSIP follows and does not write in the message; `useRoute()` in `pjsua2_extra.i` puts it aside for a URI with another host or port, and `leaveRoute()` takes it out of a call that a 3xx sends elsewhere. `test_a_number_goes_to_the_port_of_the_server`, `test_a_number_goes_over_the_tls_of_the_account`, `test_the_subscriptions_go_to_the_port_of_the_server`, `test_a_redirected_call_leaves_the_server_for_another_one`, `test_an_account_takes_no_route_from_the_one_closed_before`.
- Bug: a subscription to another host that ended was started again at the account's own server → PJSUA does it from its timer, where nothing puts the route aside, and no test ended a subscription → `core/renewals.py` stops the watching of PJSUA and starts it again in time, or when that person subscribes to us. `test_a_subscription_to_another_server_is_renewed_there`.
- Bug: a caller whose name copied that log line could stop a live subscription (never released) → the search took any line of the log, and those carry text of the other side → match the whole start of the line, with the PJSIP file that writes it. `test_a_name_that_looks_like_the_log_ends_no_subscription`.
- Bug: `PublishFailed` could come from the wrong account, and the offline presence was not sent again after a REGISTER (issue 34) → the account was guessed from the code in the log line, and PJSUA sends only the online presence in a new publication → `publishSession()` in `pjsua2_extra.i` tells which account has a session: the one that just lost it was refused, and a new one gets the offline presence. `core/publishing.py` holds it; `test_publish_failed_reaches_the_account_with_the_same_address`, `test_offline_goes_to_the_server_after_each_register`.
- Bug: the late timeout of a closed account cleared the publication of the account that took its place in PJSUA → its callback finds the account by number, and numbers are reused → `endPublish()` lets go of the session before the account closes; `test_a_closed_account_gives_its_timeout_to_no_other`. covers it also with a REGISTER left without an answer, which makes PJSUA refuse the unregister (`PJSIP_EBUSY`), and `test_a_closed_account_leaves_no_presence_on_the_server` an account whose REGISTER was refused.
- Did: Android wheels in CI, `arm64_v8a` and `x86_64` (issues 12 and 13, RFC 0002). Real calls on 127.0.0.1 pass on the emulator, on Python 3.13 to 3.15.
- What the open build points of RFC 0002 turned out to be:
  - `./configure --host=<triple>` with the NDK's own compilers is enough; `configure-android` is not needed.
  - PJSIP 2.18 needs no patch for 16 KB pages: the two flags do it, and `check_package.py` checks each segment of the library.
  - The C++ runtime is linked into the extension (`-static-libstdc++`): cibuildwheel's repair step adds no `libc++_shared.so`.
  - The Android settings stay in `build_pjsip.sh`, not in `config_site.h`: the limits are the same on every system, and `--check` compares that file.
  - PJLIB makes each Call-ID in Java there (`guid_android.c`), which has no JVM when Python loads the extension: the build takes the generator in C (`guid_simple.c`).
  - Loopback SIP and RTP work inside the emulator, and the GitHub Linux runners accelerate it (KVM).

## 2026-12-22

- Bug: the calls a transfer starts (REFER, Replaces) had no `Call` in the API → the hub adopted a call only on `Incoming`, which neither emits → `child_call()` emits `Phone.Transferred` and the hub adopts on it; `test_conference_dump_duration_and_attended_transfer` hangs one up through its `Call`.
- Checked: `scripts/check.sh` (136 unit with 8 skipped, 21 CLI).
- Did: the `.pcapng` of `trace.save()` read by `tshark`: 7 SIP messages of a local call, in order, none malformed (issue 11).
- Bug: no audio after both ends hold and resume (issue 21) → the audio was wired only when the bridge port number changed, and PJSIP reuses numbers → `onStreamDestroyed` forgets the port, so the next one is always wired, and the old links are dropped; `test_the_audio_comes_back_after_both_ends_hold`.
- Did: `Call.DtmfEnded` with the duration, `Call.DtmfSent` per digit (issue 29). Why: Sonare shows each digit with direction, method, time and duration. PJSIP has no callback for a queued digit that goes out, only a line in its log, so the core reads that line; the in-band tones are timed by the clock. `test_each_digit_has_its_method_time_and_duration` compares the events with what the far end gets, and `test_a_digit_dropped_by_a_hold_is_not_reported_as_sent` covers the digits a hold drops. Bug: an in-band digit had the time the engine thread noticed it, wrong when that thread is late (seen on the macOS runner) → time an event by when it happened, not by when it is read → `test_each_digit_has_its_method_time_and_duration`, with the thread kept busy.
- Did: `capture_rtp`, `call.rtp`, `Call.Rtp` and `trace.save(rtp=)` (issue 28), as data and not a file: the application chooses where they go. Why: Sonare exports a call with its audio in one capture. The copies come from a media transport of ours, above SRTP because PJSUA creates that first.
- Checked: `tshark` reads the SIP and both RTP streams of a local SRTP call from the saved file, none lost.
- Did: `codec=` in `dial()`, `call()` and `dial_all()` (issue 31). Why: Sonare tries which codecs a route accepts, with calls at the same time on one account.
- Did: `call.round_trip()` (issue 32). Why: the RTT of RTCP leaves out the jitter buffers and the PBX, which Sonare's users hear. It sends a tone (1600 to 2000 Hz, another one each time, so a late echo is not taken for the next) and finds it in the received audio, both counted in samples of the bridge, so the load of the machine does not enter the result; `test_the_round_trip_of_the_audio`.
- Did: `phone.recording()` and `Microphone.level()` (issue 27). Why: a screen that tests the microphone had to go through the private `_run()`. The card opens before the file, so a failure leaves an existing file alone; `test_phone_recording_the_microphone`.
- Did: `limits=` in `phone.account()` (issue 26). Why: each trunk takes its own number of calls. A dial waits for its account first and only then takes a slot of the phone.
- Did: a phone without `server` and `user` opens PJSIP alone (issue 25). Why: editing the account that happened to open first dropped the calls of every account. The shared settings stay with that phone, so they do not depend on which account is open.
- Did: `Settings.publish` and `AsyncPhone.PublishFailed` (issue 23). Why: a server that keeps the presence never learned it. PJSUA gives no callback for a refusal, so it is read from its log, and it drops the setting on unregister, so `register()` puts it back.
- Did: `set_presence(activity=)` and `Presence.activity`, "away" and "busy" (issue 24). Why: they had to go in the note, as text to guess back.
- Bug: an account that had registered, closed and opened again at once, failed with `PortInUse` → the transaction of the unregister holds the UDP transport for 5 s after `transportClose` → the port of a closed account counts as taken while it does not open; `test_a_registered_account_opens_again_at_once`.
- Bug: on Python 3.11 dials started together passed `max_calls` → `wait_for()` runs the check in another task, so several find the same slot free before one takes it → check and take without an `await` between them.
- Bug: `hold()` right after an answer with ICE failed now and then with `PJ_EINVALIDOP` → PJSUA refuses a re-INVITE while another is under way, and ICE sends its own → `hold()` and `unhold()` try again until their timeout, also after a 491; `test_a_hold_waits_for_the_reinvite_under_way`, `test_holds_of_both_ends_that_cross`.
- Bug: `playing()` silent after a hold (issue 22) → `wire()` did not connect the players of `play()` → the core keeps which plays are sounding and wires them; the Playback waits while the call's media is not active; `test_playing_goes_on_after_a_hold`.

## 2026-12-21

- Did: the warning of a slow close carries PJSIP's last 20 log lines (issue 9). Why: it said only that PJSIP was inside `libDestroy()`, not at which step.
- Did: the docs, the skill and AGENTS.md say that the trace of a call we hang up gets its last messages after the call has ended (issue 10).
- Bug: the CANCEL "late" in the trace, thought to be a macOS oddity (issue 10) → 105 of 150 cancelled calls on Linux show it: hung up before the 100, PJSIP reports DISCONNECTED at once and sends the CANCEL afterwards → a test that reads the trace of a call just hung up waits for the message; `test_cancel_before_the_answer`.
- Did: `playing()` takes `start=` and the sound has `position()` (issue 8). Why: IVR tests with long prompts, and going back a little after an interruption.
- Checked: `scripts/check.sh` (135 unit with 8 skipped, 21 CLI).
- Bug: PJSIP's `getPos()` is wrong in the last buffer of a file after `setPos()` (it returns the offset inside the 4000-byte buffer) → the position comes from the Playback's own clock, not from PJSIP → `test_phone_play_on_the_speaker` asks it 0.2 s from the end of a file.
- Left: issues and the board at https://github.com/users/oornnery/projects/7 hold what is pending.
- RFC: 0002 (accepted), Android and iOS wheels. Android first, iOS decided later; mobile wheels do not block a release at first and stay off PyPI until the Android audio is final.
- Left: phase 0 of RFC 0002, a `cp314-android_x86_64` wheel built on a branch in CI and one call on the emulator.
- Did: 0.1.31 and 0.1.32 published (15 wheels each on PyPI).
- Bug: `onRegState` read `regStatusText`, which only names the status code, and dropped `prm.reason`, where PJSIP puts the cause of a REGISTER that got no response → read the callback's own parameter before the account's summary → `test_a_refused_certificate_is_the_reason_of_the_failed_register`.
- Did: `playing()` on the phone and the call (pause, resume, wait), `call.recording()` and accounts as `async with` blocks. Why: Sonare asked for pause and resume, and the user did not want `asyncio.create_task(phone.play(...))` in their code. A pause unlinks the player from the bridge, which then stops reading the file. `account()` stays a coroutine (`async with await`), so `create_task(phone.account(...))` still works.
- Checked: against a public SIP server (Mizu), over UDP and behind NAT: REGISTER and unREGISTER, an IVR, a call between two accounts with a paused and resumed `play()`, DTMF both ways, BYE from the far end, CANCEL (487) and a 486.
- Bug: `close()` cleared `registered` only for accounts of `phone.account()` → state has to be reset on every path of a close → `test_a_closed_phone_is_not_registered`.
- Did: 0.1.29 and 0.1.30 published (15 wheels each on PyPI); 0.1.30 carries PJSIP 2.18, green in CI on the three systems with the 60-call stress.
- Did: the `stt` and `tts` extras carry `python_version < '3.15'`, and the engines say why they are missing there. Why: Sonare runs on 3.15 and its install failed; of their dependencies only onnxruntime (1.32.0) has no cp315 wheel. Remove the marker when it has one.
- Did: PJSIP 2.17 → 2.18. Upstream fixed the `AudioMediaPlayer` EOF use after free (pjsip/pjproject#5045), so `detachPlayerEof` and `drop_player` are gone; players are deleted with `destroy_native`. 2.18 makes the transport array configurable (`PJSUA_MAX_TRANSPORTS`), so `config_site.h` sets 64 instead of `build_pjsip.sh`/`.ps1` patching `pjsua_internal.h`. Bundled libSRTP is still 2.5.0.
- Checked: `build_pjsip.sh` builds 2.18 with TLS; `check.sh` (128 + 21 tests), `test.sh --native` (5) and `test_asterisk.py` (8) pass on Linux; `scripts/player_eof.cpp` against 2.18 ran 3000 players 3 times without a crash (2.17 crashed in 2 of 3). The 60-call stress, Windows and macOS: only CI.

## 2026-12-20

- Did: the rest of phase 1 of RFC 0001. Cancellation: `_run()` shields the engine job and takes an `undo`, so a cancelled `dial`, `play`, `audio` or `account` leaves nothing native behind and a cancelled `hangup` still hangs up. Sync `Phone.play(loop=True)` returns a future. Return annotations on every public method. The settings table in `docs/api.md`, with `configure()` taking every setting a call reads at start. `THIRD_PARTY_NOTICES.md` in the wheels.
- Did: `simple-phone devices` and `doctor` without a server bind any free SIP port; the command tests dial from 5089. Why: they failed whenever another phone on the machine held 5070.
- Checked: `tests/test_api.py` 46 tests pass, among them `CancellationTest` (cancel at 0, 2, 20 and 200 ms into each action) and the tests that compare the docs' table with `Settings`; `tests/test_cli.py` 20 pass with another phone on 5070.
- Bug: the Windows wheel job died with 0xC00000FD (stack overflow) → a native call destroyed after `libDestroy()`: PJLIB's assert calls `pj_thread_local_get(-1)`, which asserts again, without end. A test held the object, and so did any error raised inside the core, through its traceback → no native object leaves the engine thread, errors included → the engine clears the frames of an error before handing it over; `test_a_kept_error_does_not_keep_the_native_call`.
- Did: phase 2 of RFC 0001. Recording of both sides (`record_mix`), who ended a call and why, PDD, the source of each metric, `to_json()`, `trace.save()` as text or pcapng without secrets, sound devices that change or fail during a call (`DeviceLost`), and `--record-mix` and `--save-trace` on the command line.
- Checked: `EvidenceTest` (8 tests, real calls on 127.0.0.1: channels of the WAV measured, pcapng read back with its checksums) and the device swap and loss on ALSA null devices. The loss of a card is simulated with PJMEDIA's own event.
- Bug: with ICE, the INVITE we sent was missing from the ladder → it leaves after `dial()` returned, when nothing claimed the SIP logged before the Call-ID was known → the first event that names the call claims it; `test_trace_is_saved_without_secrets`.
- Did: phase 3 of RFC 0001. TLS on by default in every build: a static OpenSSL 3.5 on Linux and macOS (its symbols hidden, because some Pythons carry another OpenSSL), Schannel on Windows. Transport, TLS files, addresses and codecs belong to the account; `rtp_range`. The codecs of a call are cut in its SDP, because PJSUA has one list for the process.
- Checked: `tests/test_network.py` on Linux (UDP, TCP and TLS accounts on one phone, an untrusted certificate refused, SDP of each account, blind transfer, CANCEL, reopening one account during another's call) and media through a coturn relay next to the Asterisk tests.
- Bug: `wave.Error: not a WAVE file` right after a call, on the CI → the bridge closes PJMEDIA's recorder later, from its clock → our own `Recording` writes every mix and closes the file before `Ended`; `test_recording_from_the_settings_and_the_default`.
- Bug: the 0.1.26 tag was not published: on Windows `call.request("INFO")` got the INVITE's event → `request_id` was the address of the transaction, which PJSIP reuses → the core numbers them; `test_requests_and_messages_outside_and_inside_a_call`.
- Bug: the Linux wheels were built without TLS and `--check` stopped them → a static libcrypto needs `-ldl`, which glibc 2.28 keeps apart → `LIBS` in `build_pjsip.sh`; the check itself.
- Did: first part of phase 4 of RFC 0001: `tests/test_signalling.py` (lost, repeated and late SIP messages, from a bare socket instead of SIPp: no new program, and it runs on every system), `scripts/stress.py` and `scripts/player_eof.cpp`, a minimal PJSUA2 program for the player's use after free.
- Checked: the 5 signalling tests pass; `stress.py` with 5 calls passes; `player_eof` crashed in `AudioMediaPlayer::eof_cb` (gdb).
- Did: examples 13 (tkinter softphone) and 14 (voice agent), on the public API only.
- Checked: 14 with scripted STT and TTS (greeting, three turns, goodbye; no models downloaded); 13 with a fake `tkinter` that presses the buttons (dial, DTMF, hang up, incoming, answer): the window itself was never drawn, Tk is missing here.
- Checked: `stress.py` in CI: 60 of 60 calls good in both rounds, about 110% of a core, closed in 1.1 s.
- Did: 0.1.28 published (15 wheels on PyPI); 0.1.27 was tagged but stopped by a macOS test and never published. Why the test: the runner records longer than 2 s under load; the CANCEL once reached the caller's trace after its report (the test waits up to 2 s for it).
- Bug: `phone.account()` with the id of an account still closing raised "Duplicate account_id" (seen by Sonare) → the hub kept the account until the close ended → `account()` waits for that close; `test_an_account_reopens_while_it_is_still_closing`.
- Checked: G.722.1 is not in the wheels: `PJMEDIA_HAS_G7221_CODEC` is 0 in PJSIP 2.17, `g7221.o` compiles empty and `capabilities().codecs` has no G7221. The owner decided to keep it out, since Poly asks for an agreement of its own; `THIRD_PARTY_NOTICES.md` listed it by mistake.
- Left: report the player bug to PJSIP with `scripts/player_eof.cpp` (the owner decides).
- Left: twice, closing a phone took over 15 s inside `libDestroy()`, then ended by itself; once the next test could not open a phone. The engine now warns with the place where PJSIP is.
- Left: G.722.1 is compiled into the wheels and Polycom licenses its patents under its own (royalty-free) agreement: the owner should decide whether to keep that codec.

## 2026-12-19

- Did: phase 1 of RFC 0001, first part: `phone.capabilities()`, structured errors (`kind`, `native`, subclasses of `PhoneError`) and `account.close()` for one account. Why: an application needs to ask what the build can do and to tell errors apart without parsing messages.
- Did: tried the rename to sonare (`sonare-core` on PyPI, module and command `sonare`) and reverted it at the owner's request; it will be done later. `sonare-core` and `sonare` were free on PyPI; no trademark search.
- Bug: the pre-push hook failed when run from a real terminal → `tests/test_cli.py` compared plain text, and rich adds colour codes on a terminal or with `FORCE_COLOR` → the tests now use a plain console and clear those variables (checked under `script`, `FORCE_COLOR=1` and no terminal).
- Left: phase 1 still has cancellation, the sync `Phone` stop, typing, the settings table and third-party notices.
- Did: an audit of the library's real state and a phased roadmap, in [RFC 0001](rfc/0001-communication-sdk.md). Why: the planned consumers (softphone, SIP Studio, Voice AI SDK) need an SDK, not only a test phone.
- Did: branch `dev` and PR 1 with the macOS arm64 wheel build (`build_pjsip.sh` without GNU-only tools, `setup.py`, cibuildwheel, `release.yml`).
- Checked: `build_pjsip.sh` rebuilt on Linux with the ported script; the account and DID tests pass. The macOS CI had not finished.
- Checked: the candidate names on PyPI and GitHub; only Sinal and Linha are free on PyPI. No trademark search. None was accepted.
- Checked: the published wheels have no TLS on any platform (`PJSIP_TLS=0` in CI).
- Bug: the null-ALSA tests fail on a machine with a sound card → the null configuration does not define `ctl.hw`, so PJSIP opens `hw:0` → the line is still to be applied in `tests/test_cli.py` (checked by hand with `simple-phone devices`).
- Left: Phase 0 of RFC 0001: apply the ALSA fix, warn about TLS in the docs, follow PR 1.
- RFC: 0001 (accepted)
