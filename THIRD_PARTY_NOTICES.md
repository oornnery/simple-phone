# Third-party notices

The simple-phone wheels contain compiled code from the projects below. They are linked statically into `simple_phone/_native/_pjsua2`, so this file ships inside every wheel (`*.dist-info/licenses/`).

simple-phone itself is licensed under GPL-2.0-or-later (see `LICENSE`), because PJSIP is.

The full text of each license is in the PJSIP 2.17 source tree, at the path given: <https://github.com/pjsip/pjproject/tree/2.17>.

| Component | Used for | License | Copyright | License text in the PJSIP tree |
|---|---|---|---|---|
| PJSIP (pjlib, pjlib-util, pjnath, pjmedia, pjsip, pjsua2) 2.17 | SIP, media and the PJSUA2 API | GPL-2.0-or-later | Teluu Inc. and Benny Prijono | `COPYING` |
| Speex | Speex codec, echo canceller, resampler | BSD-3-Clause | Xiph.Org Foundation, Jean-Marc Valin and others | `third_party/speex/COPYING` |
| GSM 06.10 (gsm-1.0.12) | GSM codec | Permissive notice, quoted below | Jutta Degener and Carsten Bormann, Technische Universitaet Berlin | `third_party/gsm/COPYRIGHT` |
| iLBC (RFC 3951 reference code) | iLBC codec | iLBC license of Global IP Solutions, royalty-free | The Internet Society (2004); Global IP Sound | The source file headers in `third_party/ilbc/` |
| ITU-T G.722.1 reference code | G.722.1 (Siren7, Siren14) codec | ITU-T reference software; the patents are licensed by Polycom, royalty-free, under its own agreement | Polycom, Inc. (2004) | The source file headers in `third_party/g7221/` |
| libresample | Sample rate conversion | LGPL-2.1-or-later | Dominic Mazzoni, from Julius O. Smith's resample | `third_party/resample/COPYING` |
| libSRTP 2.5.0 | SRTP | BSD-3-Clause | Cisco Systems, Inc. | `third_party/srtp/LICENSE` |
| WebRTC audio processing | Echo cancellation | BSD-3-Clause, with a patent grant | The WebRTC project authors, Google Inc. | `third_party/webrtc/LICENSE`, `third_party/webrtc/PATENTS` |
| OpenSSL 3.5 (libssl, libcrypto), Linux and macOS | TLS, SRTP ciphers | Apache-2.0 | The OpenSSL Project Authors | Not there: <https://github.com/openssl/openssl/blob/openssl-3.5/LICENSE.txt> |

Apache-2.0 is compatible with version 3 of the GPL, not with version 2. The Linux and macOS wheels, taken as a whole, are therefore distributed under GPL-3.0-or-later, which the "or later" of simple-phone and PJSIP allows.

Which of them a wheel contains depends on the platform: `await phone.capabilities()` lists the codecs of the install. The wheels have no Opus and no video libraries. The Windows wheels have no OpenSSL either: their TLS is part of Windows.

## GSM 06.10

> Copyright 1992, 1993, 1994 by Jutta Degener and Carsten Bormann, Technische Universitaet Berlin
>
> Any use of this software is permitted provided that this notice is not removed and that neither the authors nor the Technische Universitaet Berlin are deemed to have made any representations as to the suitability of this software for any purpose nor are held responsible for any defects of this software. THERE IS ABSOLUTELY NO WARRANTY FOR THIS SOFTWARE.

## Not bundled

ALSA (`libasound`) on Linux and CoreAudio on macOS are used from the system. `rich` is a normal dependency, installed by pip under its own license (MIT).
