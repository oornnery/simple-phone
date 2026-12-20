"""The codecs one call offers or accepts. PJSUA keeps one list for the whole
process, so the SDP of each call is cut down to what its account asked for."""

from .config import AUTO_CODECS

STATIC = {"0": "PCMU/8000", "3": "GSM/8000", "8": "PCMA/8000", "9": "G722/8000"}


def codec_names(setting):
    """Settings.codec as upper-case names, in order of preference."""
    names = AUTO_CODECS if setting == "auto" else setting.split(",")
    return [name.strip().upper() for name in names]


def keep_codecs(sdp, names):
    """`sdp` with only the codecs of `names`, in that order, in its audio
    streams; telephone-event stays at the clock rates they use."""
    head, *streams = sdp.split("\r\nm=")
    kept = [cut(s, names) if s.startswith("audio ") else s for s in streams]
    return "\r\nm=".join([head, *kept])


def cut(stream, names):
    first, *lines = stream.split("\r\n")
    media, port, profile, *payloads = first.split()
    maps = dict(STATIC)
    for line in lines:
        if line.startswith("a=rtpmap:"):
            payload, _, encoding = line[9:].partition(" ")
            maps[payload] = encoding.upper()

    def name(payload):
        return maps.get(payload, "").split("/")[0]

    def clock(payload):
        return maps.get(payload, "").split("/")[1:2]

    keep = [p for wanted in names for p in payloads if name(p) == wanted]
    clocks = [clock(p) for p in keep]
    keep += [p for p in payloads if name(p) == "TELEPHONE-EVENT" and clock(p) in clocks]
    if not keep:  # nothing in common: PJSIP answers 488
        return stream
    gone = tuple(
        f"a={kind}:{p} "
        for p in payloads
        if p not in keep
        for kind in ("rtpmap", "fmtp")
    )
    rest = [line for line in lines if not line.startswith(gone)]
    return "\r\n".join([" ".join([media, port, profile, *keep]), *rest])
