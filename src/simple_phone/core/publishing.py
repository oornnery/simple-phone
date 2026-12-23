"""The PUBLISH (RFC 3903) of the accounts: what PJSUA does not tell."""

from __future__ import annotations

import re

from .._native import pjsua2 as pj

FAILED = re.compile(r"\(PUBLISH\) failed(?: \((\d+)/(.*)\)|, status=-?\d+, msg=(.*))")


class Publishing:
    """PJSUA has no callback for the answer to a PUBLISH: a refusal is only a
    log line, which names no account. It drops the session of that account just
    before, so the one that lost its session is the one refused."""

    def __init__(self, accounts):
        self.accounts = accounts  # the endpoint's: account_id -> Account
        self.sessions = {}  # account_id -> native session
        self.dialogs = {}  # Call-ID of a PUBLISH -> native session

    def refresh(self):
        self.sessions = {
            account.account_id: session
            for account in self.accounts.values()
            if account.config.publish
            and (session := pj.publishSession(account.getId()))
        }
        live = self.sessions.values()
        self.dialogs = {c: s for c, s in self.dialogs.items() if s in live}

    def poll(self):
        """PJSUA opens a session after a REGISTER, and sends the presence in it
        only when it is online: send the offline one, which may carry a note."""
        self.refresh()
        for account in list(self.accounts.values()):
            session = self.sessions.get(account.account_id, 0)
            opened = session and session != account.publish_session
            # Kept as 0 between two sessions: the next may have the same address.
            account.publish_session = session
            if opened and account.presence and not account.presence[0]:
                account.set_presence(*account.presence)

    def message(self, msg):
        """A PUBLISH sent (TX), or its answer (RX)."""
        self.refresh()
        if msg.is_request and msg.direction == "TX":
            known = self.dialogs.values()
            new = [a for a, s in self.sessions.items() if s not in known]
            if new and msg.call_id not in self.dialogs:
                # Online is sent as its session opens; one without presence never
                sender = max(new, key=lambda a: self.accounts[a].presence[:1])
                self.dialogs[msg.call_id] = self.sessions[sender]
        elif not msg.is_request and msg.code // 100 == 2:
            session = self.dialogs.get(msg.call_id)
            for account_id, its_own in self.sessions.items():
                if its_own == session:
                    self.accounts[account_id].publish_failed = False

    def failure(self, text):
        """(account_id, code, reason) when this log line is a refusal to tell."""
        found = FAILED.search(text)
        if found is None:
            return None
        before = self.sessions
        self.refresh()
        lost = [a for a in before if a in self.accounts and a not in self.sessions]
        if not lost or self.accounts[lost[0]].publish_failed:
            return None
        self.accounts[lost[0]].publish_failed = True
        return lost[0], int(found[1] or 0), found[2] or found[3]
