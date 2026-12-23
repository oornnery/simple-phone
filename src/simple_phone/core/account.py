"""The SIP account: REGISTER results and incoming calls."""

from .._native import pjsua2 as pj
from ..events import PhoneEvents as P
from .call import Call, destroy_native

ONLINE = {pj.PJSUA_BUDDY_STATUS_ONLINE: True, pj.PJSUA_BUDDY_STATUS_OFFLINE: False}
# RPID (RFC 4480), as far as PJSIP goes
ACTIVITIES = {"away": pj.PJRPID_ACTIVITY_AWAY, "busy": pj.PJRPID_ACTIVITY_BUSY}
ACTIVITY_NAMES = {number: name for name, number in ACTIVITIES.items()}


class Buddy(pj.Buddy):
    """Someone this account watches (presence SUBSCRIBE) or types to.
    Dialog state (BLF) comes from the NOTIFYs themselves: see LogWriter."""

    def __init__(self, account, uri, presence=False, dialog=False):
        super().__init__()
        self.account, self.uri, self.dialog = account, uri, dialog
        config = pj.BuddyConfig()
        config.uri, config.subscribe = uri, presence
        config.subscribe_dlg_event = dialog
        self.create(account, config)

    def watch(self, on):
        (self.subscribeDlgEvent if self.dialog else self.subscribePresence)(on)

    def onBuddyState(self):
        info = self.getInfo()  # presStatus points into it: keep it alive
        status = info.presStatus
        self.account.endpoint.emit(
            P.Presence,
            uri=self.uri,
            online=ONLINE.get(status.status),
            status=status.statusText,
            note=status.note,
            activity=ACTIVITY_NAMES.get(status.activity),
            account_id=self.account.account_id,
        )


class Account(pj.Account):
    def __init__(self, endpoint, config, password=None):
        super().__init__()
        self.endpoint = endpoint
        self.config = config
        self.account_id = config.account_id
        self.transport_id = None  # its own SIP transport (Endpoint.open_account)
        self.password = password
        self.registered = False
        self.presence = ()  # the last set_presence()
        self.unpublished = False  # PJSUA stopped the PUBLISH: see register()
        self.publish_failed = False  # PublishFailed was sent
        self.publish_session = 0  # the native one that has our presence
        self.buddies: dict[str, Buddy] = {}  # uri -> Buddy

    def buddy(self, uri):
        """The Buddy for `uri`, created (without subscriptions) if new."""
        if uri not in self.buddies:
            self.buddies[uri] = Buddy(self, uri)
        return self.buddies[uri]

    def subscribe(self, uri, dialog=False):
        """PJSUA keeps one subscription per buddy: presence, or dialog (BLF)."""
        self.unsubscribe(uri)
        self.buddies[uri] = Buddy(self, uri, presence=not dialog, dialog=dialog)

    def unsubscribe(self, uri):
        buddy = self.buddies.pop(uri, None)
        if buddy is not None:
            self.endpoint.renewals.forget(buddy.getId())
        destroy_native(buddy)  # ends its subscriptions

    def onIncomingSubscribe(self, prm):
        self.endpoint.renewals.subscribed(prm.fromUri)

    def drop_buddies(self):
        for uri in list(self.buddies):
            self.unsubscribe(uri)

    def set_presence(self, online=True, note="", activity=None):
        if activity is not None and activity not in ACTIVITIES:
            raise ValueError(f"activity must be one of {', '.join(ACTIVITIES)}")
        status = pj.PresenceStatus()
        if activity:
            status.activity = ACTIVITIES[activity]
        status.status = (
            pj.PJSUA_BUDDY_STATUS_ONLINE if online else pj.PJSUA_BUDDY_STATUS_OFFLINE
        )
        status.note = note
        self.presence = (online, note, activity)  # Publishing reads it as it goes
        self.setOnlineStatus(status)

    def register(self, active):
        """Unregistering ends the PUBLISH too, and PJSUA then forgets both the
        setting and the presence: put them back before a new REGISTER."""
        if not active:
            self.unpublished = self.config.publish
        elif self.unpublished:
            native = self.endpoint.account_config(
                self.config, self.password, self.transport_id
            )
            native.regConfig.disableRegOnModify = True
            self.modify(native)
            self.unpublished = False
            if self.presence:
                self.set_presence(*self.presence)
        self.setRegistration(active)

    def send_typing(self, uri, typing=True):
        params = pj.SendTypingIndicationParam()
        params.isTyping = typing
        self.buddy(uri).sendTypingIndication(params)

    def onRegState(self, prm):
        info = self.getInfo()
        code = int(info.regStatus)
        self.registered = bool(info.regIsActive)
        # prm.reason says why when no response came (a refused certificate,
        # a name that does not resolve); regStatusText only names the code.
        reason, active = prm.reason or info.regStatusText, self.registered
        self.endpoint.emit(
            P.Registration,
            code=code,
            reason=reason,
            active=active,
            expires=int(info.regExpiresSec) if active else 0,
            account_id=self.account_id,
        )

    def onSendRequest(self, prm):
        # Final response to a request sent with Endpoint.send_request().
        try:
            tsx = prm.e.body.tsxState.tsx
            self.endpoint.emit(
                P.Response,
                method=tsx.method,
                code=tsx.statusCode,
                reason=tsx.statusText,
                account_id=self.account_id,
                request_id=int(prm.userData or 0),
            )
        except (AttributeError, pj.Error):
            pass

    def onInstantMessage(self, prm):
        self.endpoint.emit(
            P.Message,
            from_uri=prm.fromUri,
            content_type=prm.contentType,
            body=prm.msgBody,
            account_id=self.account_id,
        )

    def onMwiInfo(self, prm):
        message = prm.rdata.wholeMsg.replace("\r\n", "\n")
        body = message.partition("\n\n")[2].strip()
        waiting = "messages-waiting: yes" in body.lower()
        self.endpoint.emit(
            P.Mwi, waiting=waiting, body=body, account_id=self.account_id
        )

    def onTypingIndication(self, prm):
        self.endpoint.emit(
            P.Typing,
            from_uri=prm.fromUri,
            typing=bool(prm.isTyping),
            account_id=self.account_id,
        )

    def onIncomingCall(self, prm):
        # The Call object must exist before this callback returns, or PJSUA2
        # rejects the INVITE on its own with a 500.
        call = Call(self, self.endpoint, prm.callId)
        info = call.getInfo()
        self.endpoint.dialogs[(self.account_id, info.callIdString)] = call.ref
        self.endpoint.offer(call)
