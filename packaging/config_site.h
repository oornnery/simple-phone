/* Build-time limits for the bundled PJSIP. Applied by scripts/build_pjsip.sh. */
#ifdef _WIN32  /* TLS from Windows itself; elsewhere configure finds OpenSSL */
#define PJ_HAS_SSL_SOCK          1
#define PJ_SSL_SOCK_IMP          PJ_SSL_SOCK_IMP_SCHANNEL
#endif
#ifdef __ANDROID__  /* OpenSL ES: the only one that needs neither the JVM nor Java */
#define PJMEDIA_AUDIO_DEV_HAS_OPENSL       1
#define PJMEDIA_AUDIO_DEV_HAS_ANDROID_JNI  0
#endif
#define PJSUA_MAX_ACC            64     /* upstream default: 8   */
#define PJSUA_MAX_TRANSPORTS     64     /* upstream default: 8; one per account (pjsua2_extra.i) */
#define PJSUA_MAX_CALLS          128    /* upstream default: 4   */
#define PJSUA_MAX_PLAYERS        128    /* upstream default: 32  */
#define PJSUA_MAX_RECORDERS      128    /* upstream default: 32  */
#define PJSUA_MAX_BUDDIES        1024   /* upstream default: 256 */
#define PJ_IOQUEUE_MAX_HANDLES   1024   /* each call opens RTP + RTCP sockets */
/* RTCP statistics read by Call reports (StreamStat.rtcp): */
#define PJMEDIA_RTCP_STAT_HAS_IPDV        1  /* upstream default: 0 */
#define PJMEDIA_RTCP_STAT_HAS_RAW_JITTER  1  /* upstream default: 0 */
/* RTCP-XR (RFC 3611), off per call until Settings.rtcp_xr turns it on: */
#define PJMEDIA_HAS_RTCP_XR               1  /* upstream default: 0 */
