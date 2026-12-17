// simple-phone additions to the PJSUA2 binding. scripts/build_pjsip.sh
// appends this file to pjsua2.i before it runs SWIG.

%inline %{
// Header names in compact form (i:, f:, t:, v:...) in every message PJSIP
// sends. pjsip_cfg() is process-wide: it applies to every account.
void setCompactForm(bool enabled)
{
    pjsip_cfg()->endpt.use_compact_form = enabled ? PJ_TRUE : PJ_FALSE;
}

bool getCompactForm()
{
    return pjsip_cfg()->endpt.use_compact_form == PJ_TRUE;
}
%}

%inline %{
// SendRequestParam.userData pairs a request with its onSendRequest. SWIG
// reads a Token (void *) back as an int but cannot set one from Python.
void setRequestToken(pj::SendRequestParam &prm, long long token)
{
    prm.userData = (pj::Token)(intptr_t)token;
}
%}

%inline %{
// RTP SSRC of an audio stream (OnStreamCreatedParam.stream): ours, or with
// peer the one in the far end's RTP. -1 when there is none yet.
long long streamSsrc(long long stream, bool peer)
{
    pjmedia_stream_rtp_sess_info info;
    if (!stream || pjmedia_stream_get_rtp_session_info(
            (pjmedia_stream *)(intptr_t)stream, &info) != PJ_SUCCESS)
        return -1;
    if (peer)
        return info.rx_rtp->has_peer_ssrc ? (long long)info.rx_rtp->peer_ssrc : -1;
    return (long long)pj_ntohl(info.tx_rtp->out_hdr.ssrc);
}
%}

%inline %{
// SIP transaction timers (RFC 3261 T1, T2, T4) and the transaction timeout
// (timer B/F/D), in ms. Process-wide in PJSIP, like setCompactForm.
void setSipTimers(unsigned t1, unsigned t2, unsigned t4, unsigned timeout)
{
    pjsip_tsx_set_timers(t1, t2, t4, timeout);
}
%}

%inline %{
// RTCP-XR VoIP metrics (RFC 3611) of an audio stream: what we measured
// (rx, sent to the far end) or, with peer, what the far end reported about
// our audio. Empty when XR is off or no report exists yet. The order is the
// one of XR_FIELDS in simple_phone/core/metrics.py.
pj::IntVector streamXr(long long stream, bool peer)
{
    pj::IntVector out;
#if defined(PJMEDIA_HAS_RTCP_XR) && PJMEDIA_HAS_RTCP_XR != 0
    pjmedia_rtcp_xr_stat stat;
    if (!stream || pjmedia_stream_get_stat_xr(
            (pjmedia_stream *)(intptr_t)stream, &stat) != PJ_SUCCESS)
        return out;
    const pjmedia_rtcp_xr_stream_stat &dir = peer ? stat.tx : stat.rx;
    if (dir.voip_mtc.update.sec == 0 && dir.voip_mtc.update.msec == 0)
        return out;
    const int values[] = {
        dir.voip_mtc.loss_rate, dir.voip_mtc.discard_rate,
        dir.voip_mtc.burst_den, dir.voip_mtc.gap_den,
        dir.voip_mtc.burst_dur, dir.voip_mtc.gap_dur,
        dir.voip_mtc.rnd_trip_delay, dir.voip_mtc.end_sys_delay,
        dir.voip_mtc.signal_lvl, dir.voip_mtc.noise_lvl, dir.voip_mtc.rerl,
        dir.voip_mtc.r_factor, dir.voip_mtc.mos_lq, dir.voip_mtc.mos_cq,
        dir.voip_mtc.jb_nom, dir.voip_mtc.jb_max, dir.voip_mtc.jb_abs_max,
    };
    out.assign(values, values + sizeof(values) / sizeof(values[0]));
#endif
    return out;
}
%}

%{
#include <pjsua-lib/pjsua_internal.h>

static pj_status_t simple_phone_no_event(pjmedia_event *, void *)
{
    return PJ_SUCCESS;
}
%}

%inline %{
// AudioMediaPlayer gives its WAV port an EOF callback that holds `this`, and
// never takes it back. The bridge removes ports asynchronously, so the port
// can still reach its end (every loop) after the player is deleted: the
// pjmedia event thread then calls into freed memory. Call this with the
// player's bridge slot before deleting the player.
void detachPlayerEof(int slot)
{
    for (unsigned i = 0; i < PJ_ARRAY_SIZE(pjsua_var.player); ++i) {
        pjmedia_port *port = pjsua_var.player[i].port;
        if (port && (int)pjsua_var.player[i].slot == slot)
            pjmedia_wav_player_set_eof_cb2(port, port->port_data.pdata, NULL);
    }
    // Matches no subscriber: it only waits for a callback still running.
    pjmedia_event_unsubscribe(NULL, &simple_phone_no_event, NULL, NULL);
}
%}
