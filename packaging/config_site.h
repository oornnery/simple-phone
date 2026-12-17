/* Build-time limits for the bundled PJSIP. Applied by scripts/build_pjsip.sh. */
#define PJSUA_MAX_CALLS          64     /* upstream default: 4  */
#define PJSUA_MAX_PLAYERS        64     /* upstream default: 32 */
#define PJSUA_MAX_RECORDERS      64     /* upstream default: 32 */
#define PJ_IOQUEUE_MAX_HANDLES   512    /* each call opens RTP + RTCP sockets */
/* RTCP statistics read by Call reports (StreamStat.rtcp): */
#define PJMEDIA_RTCP_STAT_HAS_IPDV        1  /* upstream default: 0 */
#define PJMEDIA_RTCP_STAT_HAS_RAW_JITTER  1  /* upstream default: 0 */
/* RTCP-XR (RFC 3611), off per call until Settings.rtcp_xr turns it on: */
#define PJMEDIA_HAS_RTCP_XR               1  /* upstream default: 0 */
