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
