"""RTP/RTCP counters from PJSIP turned into plain dicts, plus an estimated MOS."""

from datetime import datetime, timedelta, timezone


def utc_now(late=0.0):
    """Now, or `late` seconds ago."""
    return (datetime.now(timezone.utc) - timedelta(seconds=late)).isoformat()


def millis(stat):
    """PJSIP keeps min/mean/max/last in microseconds. None means no sample."""
    if not stat.n:
        return None
    return {
        key: round(getattr(stat, key) / 1000, 3)
        for key in ("min", "mean", "max", "last")
    }


# pjmedia_dir of StreamInfo.dir, named as in SDP
DIRECTIONS = {0: "inactive", 1: "sendonly", 2: "recvonly", 3: "sendrecv"}


def time_ms(value):
    """A PJSUA2 TimeVal in milliseconds."""
    return int(value.sec) * 1000 + int(value.msec)


def ssrc(value):
    """streamSsrc() result: None when there is none yet."""
    return None if value < 0 else int(value)


def codec_setting(param):
    """Packetization and features of the negotiated codec."""
    info, setting = param.info, param.setting
    frame_ms = int(info.frameLen) / max(int(info.frameLenDenum), 1)
    return {
        "ptime_ms": frame_ms * int(setting.frmPerPkt),
        "vad": bool(setting.vad),
        "plc": bool(setting.plc),
        "cng": bool(setting.cng),
    }


def jitter_buffer(jbuf):
    """Delay and frame counters of the receive jitter buffer."""
    return {
        "size_frames": int(jbuf.size),
        "frame_size_bytes": int(jbuf.frameSize),
        "prefetch": int(jbuf.prefetch),
        "min_prefetch": int(jbuf.minPrefetch),
        "max_prefetch": int(jbuf.maxPrefetch),
        "burst": int(jbuf.burst),
        "avg_burst": int(jbuf.avgBurst),
        "min_delay_ms": int(jbuf.minDelayMsec),
        "avg_delay_ms": int(jbuf.avgDelayMsec),
        "max_delay_ms": int(jbuf.maxDelayMsec),
        "dev_delay_ms": int(jbuf.devDelayMsec),
        "lost": int(jbuf.lost),
        "discarded": int(jbuf.discard),
        "empty": int(jbuf.empty),
    }


# The order of streamXr() in packaging/pjsua2_extra.i (RFC 3611 VoIP metrics)
XR_FIELDS = (
    "loss_pct", "discard_pct", "burst_density_pct", "gap_density_pct",
    "burst_ms", "gap_ms", "rtt_ms", "end_system_delay_ms",
    "signal_dbm", "noise_dbm", "rerl_db", "r_factor", "mos_lq", "mos_cq",
    "jb_nominal_ms", "jb_max_ms", "jb_abs_max_ms",
)  # fmt: skip
XR_UNAVAILABLE = 127  # RFC 3611 for levels, R factors and MOS


def xr(values):
    """RTCP-XR VoIP metrics, or None without a report. Rates come as 1/256."""
    if not values:
        return None
    raw = dict(zip(XR_FIELDS, (int(v) for v in values), strict=True))
    out: dict[str, float | None] = dict(raw)
    for name in XR_FIELDS[:4]:
        out[name] = round(raw[name] * 100 / 256, 1)
    for name in ("signal_dbm", "noise_dbm", "rerl_db", "r_factor", "mos_lq", "mos_cq"):
        if raw[name] == XR_UNAVAILABLE:
            out[name] = None
        elif name.startswith("mos"):
            out[name] = raw[name] / 10
    return out


def direction(stat):
    """RX is measured here. TX loss and jitter come from the peer's RTCP."""
    return {
        "packets": int(stat.pkt),
        "payload_bytes": int(stat.bytes),
        "lost_packets": int(stat.loss),
        "discarded_packets": int(stat.discard),
        "duplicates": int(stat.dup),
        "reordered": int(stat.reorder),
        "jitter_ms": millis(stat.jitterUsec),
        "loss_period_ms": millis(stat.lossPeriodUsec),  # gaps between losses
        "rtcp_updates": int(stat.updateCount),
    }


def estimate_mos(rx, rtt):
    """Network MOS from the ITU-T G.107 E-model with G.711 parameters.

    Uses loss, jitter and RTT only. It does not listen to the audio, so a
    silent call over a clean network still scores high.
    """
    if not rx["packets"]:
        return None
    loss = 100 * rx["lost_packets"] / (rx["packets"] + rx["lost_packets"])
    jitter = (rx["jitter_ms"] or {}).get("mean", 0)
    delay = (rtt or {}).get("mean", 0) / 2 + 2 * jitter + 40
    r = 93.2 - 0.024 * delay - max(0.0, 0.11 * (delay - 177.3))
    r = max(0.0, min(100.0, r - 95 * loss / (loss + 25.1)))
    return round(min(4.5, 1 + 0.035 * r + r * (r - 60) * (100 - r) * 7e-6), 2)
