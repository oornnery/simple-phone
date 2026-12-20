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

%{
static pj_bool_t simple_phone_user_is(const pjsua_acc *acc, const pjsip_uri *uri)
{
    const pjsip_sip_uri *sip;
    if (!uri || !(PJSIP_URI_SCHEME_IS_SIP(uri) || PJSIP_URI_SCHEME_IS_SIPS(uri)))
        return PJ_FALSE;
    sip = (const pjsip_sip_uri *)pjsip_uri_get_uri((pjsip_uri *)uri);
    return pj_stricmp(&acc->user_part, &sip->user) == 0;
}

static void simple_phone_find_acc(const pjsip_rx_data *rdata, pjsua_acc_id *acc_id)
{
    pjsip_transport *tp = rdata->tp_info.transport;
    unsigned i;
    if (pjsua_acc_is_valid(*acc_id)) {
        const pjsua_acc *acc = &pjsua_var.acc[*acc_id];
        if ((rdata->msg_info.to && simple_phone_user_is(acc, rdata->msg_info.to->uri)) ||
            (rdata->msg_info.msg->type == PJSIP_REQUEST_MSG &&
             simple_phone_user_is(acc, rdata->msg_info.msg->line.req.uri)))
            return;  /* PJSUA matched the account's user: keep it */
    }
    for (i = 0; i < pjsua_var.acc_cnt; ++i) {
        pjsua_acc_id id = pjsua_var.acc_ids[i];
        pjsua_transport_id t = pjsua_var.acc[id].cfg.transport_id;
        void *owned;
        if (!pjsua_var.acc[id].valid || t < 0 || t >= (int)PJ_ARRAY_SIZE(pjsua_var.tpdata))
            continue;
        owned = pjsua_var.tpdata[t].data.ptr;  /* UDP: the transport; TCP/TLS: its listener */
        if (owned && (owned == (void *)tp || owned == (void *)tp->factory)) {
            *acc_id = id;
            return;
        }
    }
}
%}

%inline %{
// A request whose To/Request-URI user matches no account (e.g. a DID the PBX
// put there) goes to the account that owns the transport, i.e. the SIP port,
// it arrived on. PJSUA alone only compares the transport type, so every
// account ties and the first one takes it. Call after libInit.
void routeIncomingByTransport()
{
    pjsua_var.ua_cfg.cb.on_acc_find_for_incoming = &simple_phone_find_acc;
}
%}

%inline %{
// What this build of PJSIP was compiled with: phone.capabilities() reports
// it, so an application can tell before it tries (TLS, SRTP, video).
bool buildHasTls() { return PJSIP_HAS_TLS_TRANSPORT != 0; }
bool buildHasSrtp() { return PJMEDIA_HAS_SRTP != 0; }
bool buildHasVideo() { return PJMEDIA_HAS_VIDEO != 0; }
int buildMaxCalls() { return PJSUA_MAX_CALLS; }
int buildMaxAccounts() { return PJSUA_MAX_ACC; }
%}

// The audio of a frame as bytes, in one copy. bytes(frame.buf) makes a Python
// int per byte: 200 us for 20 ms of audio, with the GIL held.
%nothread frameBytes;
%inline %{
PyObject *frameBytes(const pj::MediaFrame &frame)
{
    return PyBytes_FromStringAndSize(
        (const char *)frame.buf.data(), (Py_ssize_t)frame.buf.size());
}
%}
