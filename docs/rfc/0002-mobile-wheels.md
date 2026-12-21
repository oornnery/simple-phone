# 0002: Android and iOS wheels

- Status: accepted
- Date: 2026-12-21

## Context

simple-phone (0.1.32) publishes wheels for Linux x86_64, Windows x64 and macOS arm64, Python 3.11 to 3.15. Sonare, a softphone built on it, is packaged with Briefcase (a Windows `.msi` today). Briefcase also builds Android and iOS apps, but it installs only wheels there: nothing is compiled on the phone or in the app build. Sonare cannot reach a phone until simple-phone has wheels with Android and iOS tags.

This RFC is a plan. No code was changed, nothing was built and no test was run to write it.

### How the research was done

Every source was read on 2026-12-21. Each statement below carries one of two marks:

- **[V]** read in the source named, on that date.
- **[U]** not verified: from memory, inferred from what was read, or the source did not say. Each one is a thing to check before, or as, the first step of the phase that depends on it.

Sources: the cibuildwheel docs ([platforms](https://cibuildwheel.pypa.io/en/stable/platforms/), [options](https://cibuildwheel.pypa.io/en/stable/options/), [changelog](https://cibuildwheel.pypa.io/en/stable/changelog/)); [PEP 730](https://peps.python.org/pep-0730/) and [PEP 738](https://peps.python.org/pep-0738/) with the Python docs they point to ([Android](https://docs.python.org/3/using/android.html), [iOS](https://docs.python.org/3/using/ios.html)); the Briefcase docs ([Android](https://briefcase.beeware.org/en/stable/reference/platforms/android/gradle.html), [iOS](https://briefcase.beeware.org/en/stable/reference/platforms/iOS/xcode.html), [configuration](https://briefcase.beeware.org/en/stable/reference/configuration.html), [releases](https://briefcase.beeware.org/en/stable/about/releases/)); the [Chaquopy docs](https://chaquo.com/chaquopy/doc/current/android.html); the [mobile-forge README](https://github.com/beeware/mobile-forge); the PJSIP docs ([Android build](https://docs.pjsip.org/en/latest/get-started/android/build_gnu.html), [Android issues](https://docs.pjsip.org/en/latest/get-started/android/issues.html), [iOS build](https://docs.pjsip.org/en/latest/get-started/ios/build_gnu.html), [iOS issues](https://docs.pjsip.org/en/latest/get-started/ios/issues.html), [iOS push](https://docs.pjsip.org/en/latest/specific-guides/other/ios_push_notifications.html), [IP change](https://docs.pjsip.org/en/latest/specific-guides/network_nat/ip_change.html), [audio devices](https://docs.pjsip.org/en/latest/api/pjmedia/pjmedia-audiodev.html)); and the PJSIP source at `master` (`pjlib/src/pj/os_core_unix.c`, `pjmedia/src/pjmedia-audiodev/{oboe_dev.cpp,android_jni_dev.c,opensl_dev.c,coreaudio_dev.m}`). The source was read at `master`, not at the 2.18 tag **[U: that 2.18 is the same in these files]**.

### What the platforms require

| | Android | iOS |
|---|---|---|
| CPython support | Since 3.13 (PEP 738) **[V]** | Since 3.13 (PEP 730) **[V]** |
| Wheel tag | `android_<api>_<abi>`, e.g. `cp314-cp314-android_24_arm64_v8a` **[V]** | `ios_<min>_<arch>_<sdk>`, e.g. `cp314-cp314-ios_15_4_arm64_iphoneos`, `..._arm64_iphonesimulator`, `..._x86_64_iphonesimulator` **[V]** |
| What the tag number means | The lowest API level the wheel runs on; an app with a minimum of N takes wheels tagged N or lower **[V]** | The lowest iOS version **[V]**; that the same "or lower" rule applies **[U]** |
| Extension format | A `.so` linked to `libpython3.x.so`; no static libpython **[V]** | A `.so` in the wheel; in the app each must be a dynamic library inside its own framework. Briefcase's template converts them **[V]** |
| No universal wheel | One wheel per ABI **[V]** | One wheel per architecture and SDK **[V]** |
| `sys.platform` | `"android"` **[V]** | `"ios"` **[V]** |
| Console, subprocess | No `python` program, no console; stdin is EOF, stdout goes to Logcat; subprocesses discouraged **[V]** | No console; `subprocess`, `fork` and `spawn` raise **[V]** |
| PyPI | Takes these wheels: "can be built for Android as wheels and released on PyPI" (Python docs) **[V]** | Takes them, per a BeeWare status update of 2025 seen in a search result **[U: not read in a primary source]** |

Briefcase:

- **Android.** Binary wheels come from PyPI (the Android-tagged ones) and from Chaquopy's own index, `https://chaquo.com/pypi-13.1/`. The app is built by Chaquopy, whose minimum API level is 24. ABIs built by default: `arm64-v8a` and `x86_64` (`armeabi-v7a` too on Python 3.11 and older). **[V]** Briefcase 0.4.8 (2026-12-09) supports Python 3.16 "on all platforms except Android". **[V]** Which Python versions Chaquopy 17.2 takes **[U]**.
- **iOS.** Binary wheels come from PyPI and from BeeWare's repository on anaconda.org. The default minimum iOS is 17.0 since Briefcase 0.4.8. **[V]** Building an iOS app needs a Mac with Xcode **[U: not read, but nothing else builds one]**.
- **Local wheels.** `requires` takes a wheel file, and `requirement_installer_args = ["--find-links", "./wheels"]` points the installer at a folder. **[V]** That this reaches Chaquopy's pip on Android **[U]**.
- **mobile-forge** is "semi-retired", will not get Python 3.14, and the docs recommend cibuildwheel. **[V]**

cibuildwheel (the release workflow pins 4.3.5; iOS came in 3.0.0, Android in 3.1.0) **[V]**:

- Build identifiers exist for `cp313`, `cp314` and `cp315` only: `cp314-android_arm64_v8a`, `cp314-android_x86_64`, `cp314-ios_arm64_iphoneos`, `cp314-ios_arm64_iphonesimulator`, `cp314-ios_x86_64_iphonesimulator`. **[V]**
- The platform is chosen on the command line (`--platform android`, `--platform ios`); it cannot be set in `pyproject.toml`. **[V]**
- Android builds on Linux x86_64 or macOS, needs `curl` and Java, and takes the API level from `ANDROID_API_LEVEL` (default 24). The `pip` front end is not supported; `build` is, which is what the project uses. **[V]**
- iOS builds on macOS with Xcode. `IPHONEOS_DEPLOYMENT_TARGET` defaults to 13.0. `PATH` is cut to a known minimum during the build: every tool the build calls must be named in `xbuild-tools`. **[V]**
- Tests run on an emulator or a simulator of the build machine's architecture; other architectures are built and not tested. GitHub's Linux x86_64 runners can run the Android emulator. The test command must be a Python command (`python -m ...` or `-c`), no shell. Physical devices cannot be tested. **[V]**
- Which compiler variables `before-all` sees on Android, and whether the cut `PATH` on iOS also applies to `before-all` **[U]**.

### What PJSIP offers

Build **[V]**:

- Android: `./configure-android` wraps `./configure`. It reads `ANDROID_NDK_ROOT`, `TARGET_ABI` (default `arm64-v8a`) and `APP_PLATFORM` (the API level). The docs' `config_site.h` is `#define PJ_CONFIG_ANDROID 1` plus `#include <pj/config_site_sample.h>`. The tutorial used NDK 28. OpenSSL is built apart (`./Configure android-arm64 -D__ANDROID_API__=<n>`) and passed with `--with-ssl`.
- Android 16 KB pages: NDK r27 or newer, plus either a named PJSIP patch or `LDFLAGS="-Wl,-z,max-page-size=16384"` and `CFLAGS="-D__BIONIC_NO_PAGE_SIZE_MACRO"`. Whether 2.18 already carries the patch **[U]**. Google Play requiring 16 KB support **[U]**.
- iOS: `./configure-iphone`, one run per target, with `ARCH="-arch arm64"`, `MIN_IOS` (default 15.0), and for the simulator `DEVPATH` and `MIN_IOS="-mios-simulator-version-min=..."`. `config_site.h` is `#define PJ_CONFIG_IPHONE 1` plus the sample.
- The upstream SWIG targets on a phone are Java (Android) and nothing on iOS (the docs say to write an Objective-C wrapper). Python is named only as a SWIG target in general. Nobody upstream documents the Python binding on a phone: this project would be the first user it knows of.

TLS **[V]**: on iOS PJSIP has a native back end on Apple's Network framework (`--enable-apple-ssl`), "the recommended backend on iOS 13+"; OpenSSL also works. On Android only OpenSSL is documented. Whether the Apple back end reads certificate files **[U]**; on Windows the system back end (Schannel) does not.

Audio back ends, read in the source **[V]**:

| Back end | Needs the JVM | Needs a Java class in the app | Notes |
|---|---|---|---|
| Oboe (Android) | Yes | Yes: `org.pjsip.PjAudioDevInfo`, plus `liboboe.so` | What upstream's tutorial uses. Initialization fails without the class. No routing capability |
| JNI (Android) | Yes | No: only `android.media.AudioRecord` and `AudioTrack` | Records from `VOICE_COMMUNICATION`, plays on `STREAM_VOICE_CALL`. No routing or echo-cancel capability of its own |
| OpenSL ES (Android) | No | No | Deprecated upstream in favour of Oboe; mono only; a documented deadlock on shutdown, whose workaround is the JNI back end |
| CoreAudio (iOS) | n/a | n/a | Echo cancellation capability. Does not manage `AVAudioSession`: the app sets category, mode and activation. The routing capabilities are compiled out |

The JVM pointer is the point that decides the Android design. PJLIB keeps it in `pj_jni_jvm`, filled by its own `JNI_OnLoad`, which Android calls when Java loads a library with `System.loadLibrary`. Here Python loads the extension with `dlopen`, so `JNI_OnLoad` is not called **[U: the JVM's rule, not read today]** and the pointer stays null. The JNI and Oboe back ends then call through a null pointer: a crash, not an error. PJLIB has a setter for this case, `pj_jni_set_jvm(void *jvm)` **[V]**.

Background, read in the PJSIP docs **[V]**:

- iOS: the old "VoIP socket" that kept a registration alive in the background is gone; since iOS 16 the system kills apps that use it. The supported way is PushKit: the server holds the INVITE and sends a VoIP push; the app wakes, reports the call to CallKit before the push handler returns, registers again and receives the INVITE. `voip` in `UIBackgroundModes` is required. The audio session is activated by the app, usually in CallKit's `didActivateAudioSession`, and the sound device is opened only then. On an interruption (a mobile call), hold, close the sound device, and reopen it afterwards. Ask for the microphone at launch: opening the device in the background does not prompt.
- Both: PJSIP does not notice a network change. The app listens (Android: `ConnectivityManager.registerDefaultNetworkCallback`) and calls `handleIpChange`, which this library already exposes as `phone.ip_changed()`.
- Android: the PJSIP docs say nothing about Doze, background or push. That an app needs a foreground service to keep a registration, and FCM for a reliable incoming call when it is not running **[U]**.

## Proposal

Add Android and iOS as build targets of the same package, in phases. The first phase delivers a wheel that Sonare can install and that makes a call with the app open. Each later phase is a decision of its own.

### Scope

- Android: `arm64_v8a` (phones) and `x86_64` (emulator), API level 24, the floor of both Chaquopy and cibuildwheel.
- iOS: `arm64_iphoneos` and `arm64_iphonesimulator`, minimum 15.0 (PJSIP's default; Briefcase apps default to 17.0). `x86_64_iphonesimulator` only if someone develops on an Intel Mac.
- Python: 3.13, 3.14 and 3.15 on phones. 3.11 and 3.12 have no phone build of CPython.
- No video, as today. Codecs: PJSIP's built-in ones, no opus, as on Windows and macOS. Which built-in codecs the phone builds turn on **[U]**.

### Build

`scripts/build_pjsip.sh`:

- A target, from an environment variable (say `PJSIP_TARGET=android-arm64_v8a | android-x86_64 | ios-arm64_iphoneos | ios-arm64_iphonesimulator`; unset: today's behaviour). It picks `./configure-android` or `./configure-iphone` and sets their variables. One prefix per target (`$PJSIP_PREFIX/<target>`), because one cibuildwheel run builds wheels of several targets.
- Android: OpenSSL cross-built as the PJSIP docs show; the 16 KB flags; the audio back end of the phase (below). The ALSA check stays Linux-only.
- iOS: `--enable-apple-ssl` in place of building OpenSSL. This repeats what the project did on Windows with Schannel, and saves a cross-build.
- SWIG runs once, on the build machine; its output does not depend on the target. `--check` learns the target.

`packaging/config_site.h`:

- Android needs `PJ_ANDROID`-side settings and iOS `PJ_CONFIG_IPHONE`-side ones. The upstream sample header sets its own limits, which would clash with ours; whether to include it and override, or to copy the few lines that matter **[U: the sample was not read]**.
- The desktop limits (128 calls, 64 accounts, 1024 buddies) reserve memory a phone app does not need. Lower them on phones only if a measurement shows a cost.
- Android: choose the audio back end here (`PJMEDIA_AUDIO_DEV_HAS_ANDROID_JNI`, `PJMEDIA_AUDIO_DEV_HAS_OPENSL`).

`setup.py`:

- Read the target's prefix. Today it reads one `PJSIP_PREFIX`.
- `sys.platform == "darwin"` chooses Apple's linker flags; `"ios"` must take the same branch, or the GNU-only flags (`--strip-all`, `--exclude-libs`) break the link.
- Android: the extension is C++, so it needs the C++ runtime. Link libc++ statically into the one extension, or ship `libc++_shared.so` in the wheel. Which of the two cibuildwheel's repair step expects **[U]**.
- `pkg-config` is called at build time: on iOS it must be in `xbuild-tools`.

`pyproject.toml` and `release.yml`:

- `[tool.cibuildwheel.android]` and `[tool.cibuildwheel.ios]` tables: `build = "cp313-* cp314-* cp315-*"`, `archs`, `before-all`, `xbuild-tools`, and a test command in the `python -m` form.
- Two more matrix entries, because the platform is a command-line choice: `ubuntu-24.04` with `--platform android` and `macos-15` with `--platform ios`. The changelog of 3.1.4 says iOS needed `macos-14` then; whether `macos-15` works now **[U]**.
- `scripts/check_package.py` learns the new tags. The classifiers gain Android and iOS.
- A release grows from 15 wheels to 27 (3 Pythons x 2 ABIs on Android, 3 x 2 on iOS).

### Audio

Android, by phase:

1. **First step: OpenSL ES.** It is the only back end that needs neither the JVM pointer nor a Java class, so a wheel alone is enough. It is deprecated and mono, and upstream documents a deadlock on shutdown. It is good enough to prove the whole chain; it is not what ships to users.
2. **Then: the JNI back end with the JVM pointer handed over.** Add `pj_jni_set_jvm` to `packaging/pjsua2_extra.i` and call it before the library starts. Where the pointer comes from is the open point: Chaquopy has a `java` module for calling Java from Python **[V]**, but whether a native `JavaVM*` can be had from it, or from `JNI_GetCreatedJavaVMs` inside the extension **[U]**.
3. **Oboe only if JNI's latency or quality is not enough.** It needs a Java class and `liboboe.so` inside the app, which a wheel cannot add; the app's Gradle build would have to.

Two things the PJSIP docs ask of the app on Android: `AudioManager.MODE_IN_COMMUNICATION` during a call (some devices record at the wrong speed without it) **[V]**, and the `RECORD_AUDIO` permission, which Briefcase declares from `permission.microphone` **[V]**. Asking the user for it at run time is the app's job **[U]**.

iOS: the CoreAudio back end already exists (macOS uses it). The app owns the audio session. `permission.microphone` in Briefcase writes `NSMicrophoneUsageDescription` **[V]**.

Routing (earpiece, speaker, Bluetooth): none of the three Android back ends, nor CoreAudio as compiled, has a routing capability. Routing is done with the system's own API: `AudioManager` on Android, `AVAudioSession` on iOS. So it belongs to the app, which already speaks to the system (Chaquopy's `java` module; Rubicon-ObjC on iOS **[U]**). The library adds no routing API.

What the Python API has to expose, and no more:

- **Close and reopen the sound device while calls stay up.** iOS needs it for CallKit's activation and for interruptions; Android for the same reason when a mobile call arrives. `configure(capture_device=..., playback_device=...)` already moves calls between devices; what is missing is "no device" as a value and a way back to the default. This is the one new API of the plan, and only phase 3 needs it.
- **`AsyncPhone.DeviceLost`** already tells the app that the device failed.
- **`phone.ip_changed()`** already exists.

### Background

| Concern | Library | App (Sonare) |
|---|---|---|
| Registration while the app is open | As today | Nothing |
| Network change (Wi-Fi to mobile) | `phone.ip_changed()`, exists | Listen to the system and call it |
| Android, app in the background | Nothing | A foreground service and its notification, manifest entries (`android_manifest_*_extra_content` in Briefcase **[V]**), battery-optimization exemption **[U]** |
| Incoming call with the app closed | Open fast, register, receive the INVITE; register with the push parameters the server needs in `Contact` (RFC 8599) if the server asks for them **[U: not read]** | FCM on Android; PushKit and CallKit on iOS; the app's Java, Swift or Rubicon code for them |
| The system's call screen | The sound device closed until the system activates audio (above) | CallKit (iOS), a `ConnectionService` or Telecom on Android **[U]** |
| A server that sends the push | Nothing | A push gateway next to the PBX. A plain Asterisk does not send VoIP pushes **[U]** |

Briefcase's docs do not mention services, push or app code in Java or Swift **[V]**. `info.<key>` takes booleans and strings; arrays such as `UIBackgroundModes` are not documented **[V]**. Whether Sonare can do push and CallKit from a Briefcase project without leaving its template **[U]**; this is Sonare's largest unknown and not something the library can solve.

On iOS there is no middle ground: without PushKit and CallKit the app receives calls only while it is on screen.

### What does not apply on a phone

- **The `simple-phone` command.** No console on either system. The entry point stays in the metadata (harmless) and `cli.py` is not imported by the API. `rich` stays a dependency: it is pure Python.
- **`tests/test_cli.py` and `test_network.py`** start subprocesses: they cannot run on iOS, and should not on Android.
- **Sound devices by id.** A phone has one capture and one playback device as PJSIP sees it; `devices()` returns a short list and the ids mean little. Routing is the app's (above).
- **TLS files on iOS**, if the Apple back end behaves like Schannel **[U]**: `tls_ca_file`, `tls_cert_file` and `tls_key_file` would be ignored there.
- **`media="mic"`** needs the permission, and on iOS an active audio session, before the first call.
- **The `stt` and `tts` extras** need onnxruntime wheels for phones **[U: assumed absent]**.
- **Python 3.11 and 3.12**, opus, and video.
- **64 accounts and 128 calls**: allowed, pointless.
- **Fixed UDP ports and local port ranges** work as on any system **[U]**; a phone behind carrier NAT should prefer TCP or TLS so that a registration survives **[U]**.

### Tests

In CI, on every pull request, as today for the three desktop systems:

- Android: cibuildwheel runs the tests on the x86_64 emulator on the Linux runner. `arm64_v8a` is built and not run.
- iOS: on the arm64 simulator on the macOS runner. The device build is built and not run.
- The suite is a subset: `test_api.py`, `test_media.py` and `test_signalling.py` make calls on 127.0.0.1 with `silent`, `echo` and `wav` media and need no sound card. That loopback SIP and RTP work inside the emulator and the simulator **[U]**; it is the first thing phase 1 finds out. `native_checks.py` is run as a script today and needs a `-m` form.
- A new check: the wheel's tags and, on Android, the alignment of the `.so` (16 KB).

Manual, on a real device, because CI cannot: the microphone and the speaker, echo, routing, Bluetooth, a mobile call interrupting a SIP call, Wi-Fi to mobile data, the background, push, battery. A written checklist in `docs/development.md`, run before a release that changes anything native.

### Phases

| Phase | Delivers | Needs |
|---|---|---|
| 0. Spike (days) | An answer to the unverified build points: one `cp314-android_x86_64` wheel built by hand on a branch in CI, imported on the emulator, one call on 127.0.0.1 with `silent` media. No release | Nothing from the user. CI minutes only |
| 1. Android wheel (1 to 2 weeks **[U]**) | Android wheels for both ABIs on PyPI, tested on the emulator; OpenSL audio; TLS; Sonare installs it with Briefcase and makes a call with the app open | Phase 0 green. An Android phone for the manual check |
| 2. Android audio (about a week **[U]**) | The JNI back end with the JVM pointer; the app-side recipe (mode, permission, routing, network change) written in `docs/` and in the skill | Sonare running on a phone |
| 3. iOS wheel (1 to 2 weeks **[U]**) | iOS wheels (device and simulator), Apple TLS, tested on the simulator; "no sound device" in the API | A Mac, an Apple developer account, an iPhone |
| 4. Background on Android (not sized) | What the library owes a foreground service: a registration that survives the background, fast cold start, both measured on a phone; the app-side recipe | Sonare with a foreground service, which is app code |

The smallest useful first step is phase 0: it costs nothing but CI time, releases nothing, and turns most of the **[U]** marks of the build into facts. Android comes before iOS because it can be built and tested on Linux, where the project is developed, and needs no paid account.

### Costs

- **CI time.** Four more native builds of PJSIP (one per target) on every pull request, plus the emulator and the simulator. macOS minutes are the expensive ones on a private repository **[U: GitHub's current rates]**.
- **Release size and risk.** 27 wheels in place of 15; one more way for a release to fail. A phone job that fails blocks the release, as Windows does today, unless it is made optional at first.
- **Maintenance.** Two more systems where a PJSIP upgrade can break, with a binding upstream does not test there. The NDK, Xcode and the store rules move every year.
- **Money and hardware.** An Apple developer account, a Mac, an iPhone and an Android phone **[U: prices]**.
- **Licence.** The package is GPL-2.0-or-later because PJSIP is linked in. An app built on it is GPL too. Whether Apple's App Store terms accept a GPL app is disputed, and PJSIP sells a commercial licence for this case **[U: not read today; needs a real answer before iOS work starts]**.

### The user's answers (2026-12-21)

1. **Android first; iOS is decided later.** Phases 0 to 2 and the Android half of phase 4 are the plan. Phase 3 waits for a new decision.
2. **Sonare must receive calls while it is closed.** So phase 4 is part of the plan, not an extra.
3. **Any PBX or provider: it has to be universal.** The plan therefore cannot count on the server sending a push (RFC 8599). What follows from it:
   - Android: a foreground service keeps the process and its registration alive, with any server and no push, at a cost in battery. This is the first way to deliver "calls while closed" there, and it is the app's code. How long a registration survives Doze, and which transport and keep-alive it needs **[U]**: measured in phase 4 on the real phone.
   - iOS: no such way exists. A universal answer there needs a server of Sonare's own between the phone and the PBX, which holds the registration and sends the push. That is a product of its own and a reason more to decide iOS later.
4. **The stores: not decided, perhaps.** Nothing in phases 0 to 2 depends on it. The 16 KB flags go in from the start, so the Play Store stays possible. The GPL question for the App Store stays open with iOS.
5. **Left to the author: the phone jobs do not block a release at first.** They run on every pull request and show red when they fail, but a desktop release is published anyway. After three releases in a row with the phone jobs green, they become required like the others.
6. **Left to the author: no phone wheels on PyPI at first.** Until phase 2 is done they are artifacts of the workflow, which Sonare installs from a folder (`--find-links`). A wheel on PyPI cannot be replaced, only yanked, and the first ones carry a deprecated audio back end. From phase 2 on they are published with the others.
7. **Devices.** An Android phone is at hand for the manual checklist. An iPhone can be borrowed; no Mac was mentioned, and phase 3 needs one.

## Alternatives

- **Do nothing; Sonare on phones in another stack.** A native app on PJSIP's own Java and Objective-C bindings, or on a different SIP library, is how every PJSIP phone app is built today, and all of upstream's documentation assumes it. It gives up the one code base, which is the reason Sonare uses Briefcase. Kept as the fallback if phase 0 fails.
- **Build the wheels outside cibuildwheel** (mobile-forge, or Chaquopy's own build tool). mobile-forge is semi-retired and stops at Python 3.13. A second build system for two targets is not worth it while cibuildwheel covers them.
- **A separate package for phones** (`simple-phone-mobile`). It would keep risk away from the desktop release, at the price of two packages to version and of Sonare depending on one or the other by platform. A matrix entry that is allowed to fail gives the same safety.
- **Publish the phone wheels on a private index, not PyPI.** Possible (`--find-links`), and proposed above as an option for the first releases; not as the end state, since PyPI takes these tags.
- **Oboe from the start on Android.** It is what upstream recommends, but it needs a Java class and a shared library inside the app. That ties the library's release to the app's Gradle build before anything has run once.
- **OpenSSL on iOS too.** One TLS back end fewer to learn, and certificate files would keep working. It costs a cross-build of OpenSSL per target and goes against upstream's recommendation.

## Consequences

If accepted:

- simple-phone becomes a five-system package. `docs/development.md`, `AGENTS.md` and the skill gain a phone section; `docs/api.md` marks what differs on a phone.
- The floor for phone users is Python 3.13, Android 7.0 (API 24) and iOS 15.
- The library stays a SIP and media engine. Permissions, routing, services, push and the call screen are written down as the app's job, with a recipe, and are not wrapped by the library.
- One API addition is foreseen (the sound device closed and reopened during calls). Everything else is build work.
- The project takes on a combination nobody upstream tests: PJSUA2's Python binding on a phone. The lifetime rules in `docs/architecture.md` apply unchanged, and a crash there will be harder to diagnose than on a desktop.

If rejected or postponed: nothing changes for the desktop wheels, and Sonare stays a desktop app.

The unverified points that could change this plan, in the order they would be met: loopback calls inside the emulator; the compiler environment of `before-all` under cibuildwheel's Android build; the C++ runtime in the wheel; where a `JavaVM*` comes from in a Chaquopy app; whether PJSIP 2.18 matches the `master` source read here; the GPL on the App Store.
